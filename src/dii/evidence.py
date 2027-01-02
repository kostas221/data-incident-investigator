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
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from dii.adapters.config import IncidentConfig, default_config
from dii.adapters.warehouse import WarehouseAdapter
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

    def __init__(
        self,
        case_dir: Path | str,
        *,
        config: IncidentConfig | None = None,
        adapter: WarehouseAdapter | None = None,
    ):
        self.case_dir = Path(case_dir)
        self.case = json.loads((self.case_dir / "case.json").read_text(encoding="utf-8"))
        self.snapshot_path = safe_resolve(self.case_dir, self.case["snapshot"])
        self.snapshot_sha256 = sha256_file(self.snapshot_path)
        self.config: IncidentConfig = config or default_config()
        self.stages: dict[str, tuple[str, str]] = self.config.stage_map()
        self.model_measures: dict[str, str] = self.config.model_measures()
        self.joins: dict[str, dict] = self.config.join_map()
        self.evidence: dict[str, Evidence] = {}
        self._adapter: WarehouseAdapter | None = adapter
        self._con_cm = None
        self.con: duckdb.DuckDBPyConnection | None = None
        self._cursor_lock = threading.Lock()
        self._active_cursors: set[Any] = set()

    def __enter__(self) -> "Investigation":
        if self._adapter is None:
            self._con_cm = open_readonly(self.snapshot_path)
            self.con = self._con_cm.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        if self._con_cm is not None:
            self._con_cm.__exit__(*exc)
            self._con_cm = None
        self.con = None

    def interrupt(self) -> None:
        """Best-effort cancellation of any in-flight warehouse queries (e.g. on worker timeout)."""
        if self._adapter is not None:
            interrupt_fn = getattr(self._adapter, "interrupt", None)
            if callable(interrupt_fn):
                interrupt_fn()
            return
        with self._cursor_lock:
            cursors = list(self._active_cursors)
            con = self.con
        for cur in cursors:
            try:
                cur.interrupt()
            except Exception:
                continue
        if con is not None:
            try:
                con.interrupt()
            except Exception:
                return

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
        params = params or []
        if self._adapter is not None:
            exec_sql = sql.replace("?", "%s") if getattr(self._adapter, "dialect", "duckdb") == "postgres" else sql
            columns, rows = self._adapter.query(exec_sql, params)
        else:
            if self.con is None:
                raise RuntimeError("Investigation is not open (use `with Investigation(...) as inv:`)")
            cur = self.con.cursor()
            with self._cursor_lock:
                self._active_cursors.add(cur)
            try:
                cur.execute(sql, params)
                rows = cur.fetchall()
                columns = [d[0] for d in cur.description]
            finally:
                with self._cursor_lock:
                    self._active_cursors.discard(cur)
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

    def _sum_rows(
        self, ev: Evidence, relation: str, measure: str, day: date, date_col: str | None = None
    ) -> dict:
        col = date_col or self.config.date_column
        cents, rows = self._q(
            ev, f"select coalesce(sum({measure}), 0), count(*) from {relation} where {col} = ?", [day]
        )[0]
        return {"cents": int(cents), "rows": int(rows)}

    def _raw_totals_sql(self) -> str:
        cfg = self.config
        return (
            f"select coalesce(sum({cfg.raw_measure_sql}), 0), count(*) from {cfg.raw_orders_table}"
            f" where {cfg.raw_filter_sql}"
            f" and cast(timezone('{cfg.timezone}', {cfg.raw_timestamp_column}) as date) = ?"
        )

    def _control_table_parts(self) -> tuple[str, str]:
        table = self.config.source_control_table
        if "." in table:
            schema, name = table.split(".", 1)
            return schema, name
        return "main", table

    # -- producers: one Evidence each -------------------------------------------------------

    def stage_totals(self, period: str) -> Evidence:
        """The metric at every pipeline stage for one period."""
        ev = self._new("stage_totals", "all", period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            stages = {
                s: self._sum_rows(ev, rel, m, day, self.config.stage_date_column(s))
                for s, (rel, m) in self.stages.items()
            }
            if all(v["rows"] == 0 for v in stages.values()):
                raise NoData(f"rows for {self.config.date_column} {period}", {"stages": stages})
            ev.result = {"stages": stages}

        return self._record(ev, fill)

    def staging_reconciliation(self, period: str) -> Evidence:
        """Compare raw.orders (under the authoritative metric definition) against main.stg_orders."""
        loaded_rel, loaded_measure = self.stages["loaded"]
        loaded_model = loaded_rel.split(".")[-1]
        ev = self._new("staging_reconciliation", loaded_model, period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            raw_cents, raw_rows = self._q(ev, self._raw_totals_sql(), [day])[0]
            raw_cents, raw_rows = int(raw_cents), int(raw_rows)
            stg = self._sum_rows(ev, loaded_rel, loaded_measure, day, self.config.stage_date_column("loaded"))
            if raw_rows == 0 and stg["rows"] == 0:
                raise NoData(
                    f"rows for {self.config.date_column} {period} in {self.config.raw_orders_table}/{loaded_model}"
                )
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
            loaded_rel, loaded_measure = self.stages["loaded"]
            loaded = self._sum_rows(ev, loaded_rel, loaded_measure, day, self.config.stage_date_column("loaded"))
            result = {"control_cents": None, "loaded_cents": loaded["cents"], "loaded_rows": loaded["rows"],
                      "gap_cents": None}
            ctrl_schema, ctrl_name = self._control_table_parts()
            has_table = self._q(
                ev,
                f"select count(*) from information_schema.tables"
                f" where table_schema = '{ctrl_schema}' and table_name = '{ctrl_name}'",
            )[0][0]
            if not has_table:
                raise NoData(self.config.source_control_table, result)
            rows = self._q(
                ev,
                f"select {self.config.source_control_measure_column} from {self.config.source_control_table}"
                f" where {self.config.date_column} = ?",
                [day],
            )
            if not rows:
                raise NoData(f"{self.config.source_control_table} row for {period}", result)
            result["control_cents"] = int(rows[0][0])
            result["gap_cents"] = int(rows[0][0]) - loaded["cents"]
            ev.result = result

        return self._record(ev, fill)

    def raw_load_totals(self, period: str) -> Evidence:
        """Independent control total vs raw.orders directly (separates ingestion load loss from staging SQL bugs)."""
        ev = self._new("raw_load_totals", "loaded", period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            raw_cents, raw_rows = self._q(ev, self._raw_totals_sql(), [day])[0]
            raw_cents, raw_rows = int(raw_cents), int(raw_rows)
            result = {"control_cents": None, "raw_cents": raw_cents, "raw_rows": raw_rows, "gap_cents": None}
            ctrl_schema, ctrl_name = self._control_table_parts()
            has_table = self._q(
                ev,
                f"select count(*) from information_schema.tables"
                f" where table_schema = '{ctrl_schema}' and table_name = '{ctrl_name}'",
            )[0][0]
            if not has_table:
                raise NoData(self.config.source_control_table, result)
            rows = self._q(
                ev,
                f"select {self.config.source_control_measure_column} from {self.config.source_control_table}"
                f" where {self.config.date_column} = ?",
                [day],
            )
            if not rows:
                raise NoData(f"{self.config.source_control_table} row for {period}", result)
            result["control_cents"] = int(rows[0][0])
            result["gap_cents"] = int(rows[0][0]) - raw_cents
            ev.result = result

        return self._record(ev, fill)

    def version_comparison(self, model: str, period: str) -> Evidence:
        """Before-SQL vs after-SQL of `model` on the same upstream tables, for one period."""
        ev = self._new("version_comparison", model, period, {})

        def fill(ev: Evidence) -> None:
            day = date.fromisoformat(period)
            measure = self.model_measures[model]
            date_col = self.config.stage_date_column(model)
            dep = self.deployed_models.get(model)
            if dep is None:
                raise NoData(f"a deployment of {model} in this case (no before/after SQL)")
            out = {}
            for kind in ("before", "after"):
                sql = render_model_sql(self._read(ev, dep[f"sql_{kind}"]))
                cents, rows = self._q(
                    ev,
                    f"select coalesce(sum({measure}), 0), count(*) from ({sql}) as v where {date_col} = ?",
                    [day],
                )[0]
                out[kind] = {"cents": int(cents), "rows": int(rows)}
            if out["before"]["rows"] == 0 and out["after"]["rows"] == 0:
                raise NoData(f"rows for {date_col} {period} in either version of {model}")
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
            if model not in self.joins:
                raise ValueError(f"no join specification for {model}; known: {sorted(self.joins)}")
            spec, key = self.joins[model], self.joins[model]["row_key"]
            measure = self.model_measures.get(model, "net_cents")
            date_col = self.config.stage_date_column(model)
            down_rel = self.stages.get(model, (f"main.{model}", measure))[0]
            day = date.fromisoformat(period)
            up = self._sum_rows(ev, spec["upstream"], measure, day, date_col)
            if up["rows"] == 0:
                raise NoData(f"upstream rows ({spec['upstream']}) for {date_col} {period}")
            down = self._sum_rows(ev, down_rel, measure, day, date_col)
            dropped_cte = (
                f"with dropped as (select u.* from {spec['upstream']} as u where u.{date_col} = ?"
                f" and not exists (select 1 from {down_rel} as m where m.{key} = u.{key}))"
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
                f"select {key}, count(*) as n, sum({measure}) as sum_net, min({measure}) as min_net from {down_rel}"
                f" where {date_col} = ? group by {key} having count(*) > 1) as d"
                f" left join (select {key}, sum({measure}) as net_cents from {spec['upstream']}"
                f" where {date_col} = ? group by {key}) as u on u.{key} = d.{key}",
                [day, day],
            )[0]
            ev.result = {
                "upstream_cents": up["cents"], "upstream_rows": up["rows"],
                "downstream_cents": down["cents"], "downstream_rows": down["rows"],
                "dropped_count": int(row[0]), "dropped_cents": int(row[1]),
                "kept_by_key_cents": dict(zip(spec["keys"], (int(x) for x in row[2:]), strict=True)),
                "dropped_sample": sample,
                "duplicated_rows": int(dup_rows), "duplicated_cents": int(dup_cents),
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
