"""Evidence: every observation an investigator makes, bound to case, run, snapshot, metric and period.

An `evidence_id` is a deterministic hash of what was asked (kind, stage, period, params) and of what
it was asked against (case, dbt run, snapshot bytes). The record stores every SQL statement with its
typed parameters and the rows it returned, plus the hash of every file it read, so anyone can replay
it (`dii-evidence ... --replay`) and get the same numbers.

Status distinguishes three outcomes that must never be confused:
    ok       - measured; a 0 here is a measured zero
    no_data  - nothing to measure; `missing` names what is absent
    error    - the observation failed to execute; `error` holds the message
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb

from dii.snapshot import open_readonly, render_model_sql

# stage -> (relation, measure column), in lineage order.
STAGES = {
    "loaded": ("main.stg_orders", "net_cents"),
    "int_orders_with_store": ("main.int_orders_with_store", "net_cents"),
    "fct_daily_revenue": ("main.fct_daily_revenue", "net_revenue_cents"),
}
MODEL_MEASURES = {
    "stg_orders": "net_cents",
    **{name: measure for name, (_, measure) in STAGES.items() if name != "loaded"},
}

# Join inspection is defined per model: what it reads, what it looks up, which candidate keys exist.
JOINS = {
    "int_orders_with_store": {
        "upstream": "main.stg_orders",
        "lookup": "main.stg_stores",
        "row_key": "order_id",
        "keys": ["store_id", "store_code"],
    }
}

DROPPED_SAMPLE = 10


class NoData(Exception):
    """Raised inside a producer when there is nothing to measure."""

    def __init__(self, missing: str, partial: dict | None = None):
        super().__init__(missing)
        self.missing = missing
        self.partial = partial or {}


@dataclass
class Evidence:
    evidence_id: str
    kind: str
    case_id: str
    run_id: str
    snapshot_sha256: str
    metric: str
    stage: str
    period: str | None
    params: dict
    queries: list[dict]
    inputs: list[dict]  # files read: {"path": relative to case dir, "sha256": ...}
    result: dict
    status: str = "ok"  # ok | no_data | error
    missing: list[str] = field(default_factory=list)
    error: str | None = None

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Evidence":
        return cls(**data)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_jsonable(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return value


def encode_param(value) -> dict:
    if isinstance(value, date):
        return {"type": "date", "value": value.isoformat()}
    return {"type": type(value).__name__, "value": value}


def decode_param(p: dict):
    return date.fromisoformat(p["value"]) if p["type"] == "date" else p["value"]


def safe_resolve(base: Path, rel_path: str | Path) -> Path:
    """Resolve `rel_path` under `base`, rejecting path traversal outside `base`."""
    base_resolved = base.resolve()
    target = (base_resolved / rel_path).resolve()
    if not target.is_relative_to(base_resolved):
        raise ValueError(f"path {rel_path!r} escapes {base}")
    return target


def _strip_sql_comments(sql: str) -> str:
    """Remove `--` line comments and `/* ... */` block comments without touching string literals."""
    return re.sub(r"'(?:''|[^'])*'|/\*[\s\S]*?\*/|--[^\r\n]*",
                  lambda m: m.group(0) if m.group(0).startswith("'") else " ", sql)


def _normalize_sql_lines(sql: str) -> list[str]:
    """Normalize SQL into clause-tagged lines so `WHERE ... AND` is not mistaken for `JOIN ... AND`."""
    cleaned = _strip_sql_comments(sql)
    # Break before major SQL clause keywords when a query is written on fewer lines.
    cleaned = re.sub(
        r"\b((?:inner|left|right|full|cross)(?:\s+outer)?\s+join|join|where|group\s+by|having|order\s+by|qualify|union|select|from)\b",
        r"\n\1",
        cleaned,
        flags=re.IGNORECASE,
    )
    lines = []
    for line in cleaned.splitlines():
        line = re.sub(r"\s+", " ", line).strip().lower().rstrip(",")
        if line:
            lines.append(line)
    return lines


_JOIN_START = re.compile(r"^((inner|left|right|full|cross)( outer)? )?join ")
_NON_JOIN_CLAUSE = re.compile(r"^(select|from|where|group by|having|order by|qualify|limit|union|with)\b")


def _join_only_diff(before_lines: list[str], after_lines: list[str], changed: list[str]) -> bool:
    """True only if every changed line is inside a JOIN/ON clause (never WHERE/HAVING/SELECT)."""
    if not changed:
        return False

    def tag_clauses(lines: list[str]) -> list[tuple[str, bool]]:
        in_join = False
        tagged = []
        for line in lines:
            if _JOIN_START.match(line):
                in_join = True
            elif _NON_JOIN_CLAUSE.match(line):
                in_join = False
            tagged.append((line, in_join))
        return tagged

    in_join_lines = {line for line, flag in tag_clauses(before_lines) + tag_clauses(after_lines) if flag}
    non_join_lines = {line for line, flag in tag_clauses(before_lines) + tag_clauses(after_lines) if not flag}
    for d in changed:
        line = d[2:]
        if _JOIN_START.match(line):
            continue
        if line in non_join_lines or line not in in_join_lines:
            return False
        if not (line.startswith("on ") or line.startswith("and ") or line.startswith("or ")):
            return False
    return True


def _join_only_ast(before: str, after: str) -> bool | None:
    """AST-based check via sqlglot: True iff only JOIN type/condition changed (None if unparseable)."""
    try:
        import sqlglot
        from sqlglot import exp

        b_sql = render_model_sql(before) if ("{{" in before or "{%" in before) else before
        a_sql = render_model_sql(after) if ("{{" in after or "{%" in after) else after
        b_ast = sqlglot.parse_one(b_sql, read="duckdb")
        a_ast = sqlglot.parse_one(a_sql, read="duckdb")
    except Exception:
        return None
    if b_ast == a_ast:
        return False

    def strip_joins(tree):
        copy = tree.copy()
        for join in copy.find_all(exp.Join):
            for key in ("on", "using", "side", "kind"):
                join.set(key, None)
        return copy

    return strip_joins(b_ast) == strip_joins(a_ast)


def sql_diff(before: str, after: str) -> dict:
    """Changed lines between two model versions, and whether only join conditions changed."""
    before_lines = _normalize_sql_lines(before)
    after_lines = _normalize_sql_lines(after)
    changed = [
        d for d in difflib.ndiff(before_lines, after_lines)
        if d[:2] in ("- ", "+ ")
    ]
    ast_result = _join_only_ast(before, after)
    join_only = ast_result if ast_result is not None else _join_only_diff(before_lines, after_lines, changed)
    unified = "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), "before", "after"))
    return {"changed_lines": changed, "join_only": join_only, "unified_diff": unified}


class Investigation:
    """Opens one case snapshot read-only and records evidence against it."""

    def __init__(self, case_dir: Path | str):
        self.case_dir = Path(case_dir)
        self.case = json.loads((self.case_dir / "case.json").read_text(encoding="utf-8"))
        self.snapshot_path = safe_resolve(self.case_dir, self.case["snapshot"])
        self.snapshot_sha256 = sha256_file(self.snapshot_path)
        self.evidence: dict[str, Evidence] = {}
        self._con_cm = None
        self.con: duckdb.DuckDBPyConnection | None = None

    def __enter__(self) -> "Investigation":
        self._con_cm = open_readonly(self.snapshot_path)
        self.con = self._con_cm.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        if self._con_cm is not None:
            self._con_cm.__exit__(*exc)
        self.con = None

    # -- bookkeeping -------------------------------------------------------------------------

    @property
    def run_id(self) -> str:
        return self.case["run"]["invocation_id"]

    @property
    def metric(self) -> str:
        return self.case["alert"]["metric"]

    @property
    def deployed_models(self) -> dict[str, dict]:
        return {d["model"]: d for d in self.case["deployments"]}

    def _new(self, kind: str, stage: str, period: str | None, params: dict) -> Evidence:
        key = json.dumps(
            [kind, stage, period, params, self.case["case_id"], self.run_id, self.snapshot_sha256],
            sort_keys=True,
        )
        return Evidence(
            evidence_id="ev_" + hashlib.sha256(key.encode()).hexdigest()[:16],
            kind=kind, case_id=self.case["case_id"], run_id=self.run_id,
            snapshot_sha256=self.snapshot_sha256, metric=self.metric, stage=stage, period=period,
            params=params, queries=[], inputs=[], result={},
        )

    def _q(self, ev: Evidence, sql: str, params: list | None = None) -> list[tuple]:
        """Execute and record one statement on an isolated cursor: SQL, typed params, columns and rows."""
        if self.con is None:
            raise RuntimeError("Investigation is not open (use `with Investigation(...) as inv:`)")
        params = params or []
        cur = self.con.cursor()
        try:
            cur.execute(sql, params)
            rows = cur.fetchall()
            columns = [d[0] for d in cur.description]
        finally:
            cur.close()
        ev.queries.append({
            "sql": sql,
            "params": [encode_param(p) for p in params],
            "columns": columns,
            "rows": [to_jsonable(list(r)) for r in rows],
        })
        return rows

    def _read(self, ev: Evidence, rel_path: str) -> str:
        path = safe_resolve(self.case_dir, rel_path)
        data = path.read_bytes()
        ev.inputs.append({"path": rel_path, "sha256": sha256_bytes(data)})
        return data.decode("utf-8")

    def _record(self, ev: Evidence, fill) -> Evidence:
        try:
            fill(ev)
        except NoData as nd:
            ev.status, ev.missing, ev.result = "no_data", [nd.missing], nd.partial
        except Exception as exc:  # recorded, never swallowed silently
            ev.status, ev.error, ev.result = "error", f"{type(exc).__name__}: {exc}", {}
        self.evidence[ev.evidence_id] = ev
        return ev

    def save(self, out_dir: Path | str) -> None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for ev in self.evidence.values():
            (out / f"{ev.evidence_id}.json").write_text(
                json.dumps(ev.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")

    def _sum_rows(self, ev: Evidence, relation: str, measure: str, day: date) -> dict:
        cents, rows = self._q(
            ev, f"select coalesce(sum({measure}), 0), count(*) from {relation} where business_date = ?", [day]
        )[0]
        return {"cents": cents, "rows": rows}

    # -- producers: one Evidence each -------------------------------------------------------

    def stage_totals(self, period: str) -> Evidence:
        """The metric at every pipeline stage for one period."""
        ev = self._new("stage_totals", "all", period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            stages = {s: self._sum_rows(ev, rel, m, day) for s, (rel, m) in STAGES.items()}
            if all(v["rows"] == 0 for v in stages.values()):
                raise NoData(f"rows for business_date {period}", {"stages": stages})
            ev.result = {"stages": stages}

        return self._record(ev, fill)

    def staging_reconciliation(self, period: str) -> Evidence:
        """Compare raw.orders (under the authoritative metric definition) against main.stg_orders."""
        ev = self._new("staging_reconciliation", "stg_orders", period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            raw_cents, raw_rows = self._q(
                ev,
                "select coalesce(sum(gross_cents - refund_cents), 0), count(*) from raw.orders"
                " where status = 'completed' and cast(timezone('Europe/Athens', ordered_at) as date) = ?",
                [day],
            )[0]
            stg = self._sum_rows(ev, "main.stg_orders", "net_cents", day)
            if raw_rows == 0 and stg["rows"] == 0:
                raise NoData(f"rows for business_date {period} in raw.orders/stg_orders")
            ev.result = {
                "raw_cents": raw_cents, "raw_rows": raw_rows,
                "stg_cents": stg["cents"], "stg_rows": stg["rows"],
                "effect_cents": stg["cents"] - raw_cents,
            }

        return self._record(ev, fill)

    def source_totals(self, period: str) -> Evidence:
        """Independent control total vs loaded orders for one period."""
        ev = self._new("source_totals", "source", period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            loaded = self._sum_rows(ev, *STAGES["loaded"], day)
            result = {"control_cents": None, "loaded_cents": loaded["cents"], "loaded_rows": loaded["rows"],
                      "gap_cents": None}
            has_table = self._q(
                ev,
                "select count(*) from information_schema.tables"
                " where table_schema = 'source_control' and table_name = 'daily_totals'",
            )[0][0]
            if not has_table:
                raise NoData("source_control.daily_totals", result)
            rows = self._q(
                ev, "select net_revenue_cents from source_control.daily_totals where business_date = ?", [day]
            )
            if not rows:
                raise NoData(f"source_control.daily_totals row for {period}", result)
            result["control_cents"] = rows[0][0]
            result["gap_cents"] = rows[0][0] - loaded["cents"]
            ev.result = result

        return self._record(ev, fill)

    def version_comparison(self, model: str, period: str) -> Evidence:
        """Before-SQL vs after-SQL of `model` on the same upstream tables, for one period."""
        ev = self._new("version_comparison", model, period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            measure = MODEL_MEASURES[model]
            dep = self.deployed_models.get(model)
            if dep is None:
                raise NoData(f"a deployment of {model} in this case (no before/after SQL)")
            out = {}
            for kind in ("before", "after"):
                sql = render_model_sql(self._read(ev, dep[f"sql_{kind}"]))
                cents, rows = self._q(
                    ev,
                    f"select coalesce(sum({measure}), 0), count(*) from ({sql}) as v where business_date = ?",
                    [day],
                )[0]
                out[kind] = {"cents": cents, "rows": rows}
            if out["before"]["rows"] == 0 and out["after"]["rows"] == 0:
                raise NoData(f"rows for business_date {period} in either version of {model}")
            ev.result = {
                "before_cents": out["before"]["cents"], "before_rows": out["before"]["rows"],
                "after_cents": out["after"]["cents"], "after_rows": out["after"]["rows"],
                "effect_cents": out["after"]["cents"] - out["before"]["cents"],
            }

        return self._record(ev, fill)

    def join_inspection(self, model: str, period: str) -> Evidence:
        """Rows lost or duplicated by the model's JOIN, their value, and which candidate key keeps them."""
        ev = self._new("join_inspection", model, period, {})

        def fill(ev: Evidence) -> None:
            if model not in JOINS:
                raise ValueError(f"no join specification for {model}; known: {sorted(JOINS)}")
            spec, key = JOINS[model], JOINS[model]["row_key"]
            measure = MODEL_MEASURES.get(model, "net_cents")
            day = date.fromisoformat(period)
            up = self._sum_rows(ev, spec["upstream"], measure, day)
            if up["rows"] == 0:
                raise NoData(f"upstream rows ({spec['upstream']}) for business_date {period}")
            down = self._sum_rows(ev, f"main.{model}", measure, day)
            dropped_cte = (
                f"with dropped as (select u.* from {spec['upstream']} as u where u.business_date = ?"
                f" and not exists (select 1 from main.{model} as m where m.{key} = u.{key}))"
            )
            kept = ",\n  ".join(
                f"coalesce(sum(case when k_{k}.{k} is not null then d.{measure} end), 0) as kept_by_{k}"
                for k in spec["keys"]
            )
            key_joins = "\n".join(
                f"left join (select distinct {k} from {spec['lookup']}) as k_{k} on k_{k}.{k} = d.{k}"
                for k in spec["keys"]
            )
            row = self._q(
                ev,
                f"{dropped_cte}\nselect count(*) as dropped_count, coalesce(sum(d.{measure}), 0) as dropped_cents,"
                f"\n  {kept}\nfrom dropped as d\n{key_joins}",
                [day],
            )[0]
            sample = [r[0] for r in self._q(
                ev, f"{dropped_cte}\nselect {key} from dropped order by {key} limit {DROPPED_SAMPLE}", [day])]
            dup_rows, dup_cents = self._q(
                ev,
                f"select coalesce(sum(d.n - 1), 0), coalesce(sum(d.sum_net - coalesce(u.net_cents, d.min_net)), 0) from ("
                f"select {key}, count(*) as n, sum({measure}) as sum_net, min({measure}) as min_net from main.{model}"
                f" where business_date = ? group by {key} having count(*) > 1) as d"
                f" left join (select {key}, sum({measure}) as net_cents from {spec['upstream']}"
                f" where business_date = ? group by {key}) as u on u.{key} = d.{key}",
                [day, day],
            )[0]
            ev.result = {
                "upstream_cents": up["cents"], "upstream_rows": up["rows"],
                "downstream_cents": down["cents"], "downstream_rows": down["rows"],
                "dropped_count": row[0], "dropped_cents": row[1],
                "kept_by_key_cents": dict(zip(spec["keys"], row[2:], strict=True)),
                "dropped_sample": sample,
                "duplicated_rows": dup_rows, "duplicated_cents": dup_cents,
            }

        return self._record(ev, fill)

    def model_diff(self, model: str) -> Evidence:
        """What changed in the model's SQL, and when it was deployed."""
        ev = self._new("model_diff", model, None, {})

        def fill(ev: Evidence) -> None:
            dep = self.deployed_models.get(model)
            if dep is None:
                raise NoData(f"a deployment of {model} in this case")
            before, after = self._read(ev, dep["sql_before"]), self._read(ev, dep["sql_after"])
            ev.result = {"deployed_at": dep["deployed_at"], **sql_diff(before, after)}

        return self._record(ev, fill)

    def lineage(self, model: str) -> Evidence:
        """Upstream/downstream of the model from manifest.json and its run from run_results.json."""
        ev = self._new("lineage", model, None, {})

        def fill(ev: Evidence) -> None:
            manifest = json.loads(self._read(ev, "artifacts/manifest.json"))
            run_results = json.loads(self._read(ev, "artifacts/run_results.json"))
            uid = next((u for u, n in manifest["nodes"].items() if n.get("name") == model), None)
            if uid is None:
                raise ValueError(f"model {model} is not in manifest.json")
            parents, children = manifest["parent_map"], manifest["child_map"]

            def walk(start: str, graph: dict) -> list[str]:
                seen, stack = [], list(graph.get(start, []))
                while stack:
                    n = stack.pop()
                    if n not in seen:
                        seen.append(n)
                        stack.extend(graph.get(n, []))
                return sorted(seen)

            node = manifest["nodes"][uid]
            run = next((r for r in run_results["results"] if r["unique_id"] == uid), None)
            rows = self._q(ev, f"select count(*) from main.{model}")[0][0]
            ev.result = {
                "unique_id": uid,
                "relation_name": node["relation_name"],
                "materialized": node["config"].get("materialized"),
                "checksum": node["checksum"]["checksum"],
                "parents": sorted(parents.get(uid, [])),
                "upstream": walk(uid, parents),
                "children": sorted(children.get(uid, [])),
                "downstream": walk(uid, children),
                "run": None if run is None else {
                    "invocation_id": run_results["metadata"]["invocation_id"],
                    "generated_at": run_results["metadata"]["generated_at"],
                    "status": run["status"],
                    "execution_time_s": run["execution_time"],
                    "message": run.get("message"),
                },
                "row_count_in_snapshot": rows,
                "deployment": self.deployed_models.get(model),
            }

        return self._record(ev, fill)
