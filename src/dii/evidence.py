"""Evidence: every observation an investigator makes, bound to case, run, snapshot, metric and period.

An `evidence_id` is a deterministic hash of what was asked (kind, stage, period, params) and of what
it was asked against (case, dbt run, snapshot bytes). The record stores the exact SQL and parameters,
so anyone can re-run it against the same snapshot and get the same number.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import duckdb

from dii.snapshot import open_readonly, render_model_sql

# stage -> (relation, measure column), in lineage order.
STAGES = {
    "loaded": ("main.stg_orders", "net_cents"),
    "int_orders_with_store": ("main.int_orders_with_store", "net_cents"),
    "fct_daily_revenue": ("main.fct_daily_revenue", "net_revenue_cents"),
}
MODEL_MEASURES = {name: measure for name, (_, measure) in STAGES.items() if name != "loaded"}

# Join inspection is defined per model: what it reads, what it looks up, which candidate keys exist.
JOINS = {
    "int_orders_with_store": {
        "upstream": "main.stg_orders",
        "lookup": "main.stg_stores",
        "keys": ["store_id", "store_code"],
    }
}


@dataclass
class Evidence:
    evidence_id: str
    kind: str  # source_agreement | version_comparison | dropped_records
    case_id: str
    run_id: str
    snapshot_sha256: str
    metric: str
    stage: str
    period: str
    params: dict
    queries: list[dict]
    result: dict
    status: str = "ok"  # ok | error
    error: str | None = None

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Evidence":
        return cls(**data)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_sql_lines(sql: str) -> list[str]:
    lines = []
    for line in sql.splitlines():
        line = re.sub(r"\s+", " ", line.split("--", 1)[0]).strip().lower().rstrip(",")
        if line:
            lines.append(line)
    return lines


_JOIN_LINE = re.compile(r"^((inner|left|right|full|cross)( outer)? )?join |^on |^and ")


def sql_diff(before: str, after: str) -> dict:
    """Changed lines between two model versions, and whether only join conditions changed."""
    changed = [
        d for d in difflib.ndiff(_normalize_sql_lines(before), _normalize_sql_lines(after))
        if d[:2] in ("- ", "+ ")
    ]
    join_only = bool(changed) and all(_JOIN_LINE.match(d[2:]) for d in changed)
    return {"changed_lines": changed, "join_only": join_only}


class Investigation:
    """Opens one case snapshot read-only and records evidence against it."""

    def __init__(self, case_dir: Path | str):
        self.case_dir = Path(case_dir)
        self.case = json.loads((self.case_dir / "case.json").read_text(encoding="utf-8"))
        self.snapshot_path = self.case_dir / self.case["snapshot"]
        self.snapshot_sha256 = sha256_file(self.snapshot_path)
        self.evidence: dict[str, Evidence] = {}
        self._con_cm = None
        self.con: duckdb.DuckDBPyConnection | None = None

    def __enter__(self) -> "Investigation":
        self._con_cm = open_readonly(self.snapshot_path)
        self.con = self._con_cm.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        self._con_cm.__exit__(*exc)
        self.con = None

    # -- bookkeeping -------------------------------------------------------------------------

    @property
    def run_id(self) -> str:
        return self.case["run"]["invocation_id"]

    @property
    def metric(self) -> str:
        return self.case["alert"]["metric"]

    def _new(self, kind: str, stage: str, period: str, params: dict) -> Evidence:
        key = json.dumps(
            [kind, stage, period, params, self.case["case_id"], self.run_id, self.snapshot_sha256],
            sort_keys=True,
        )
        evidence_id = "ev_" + hashlib.sha256(key.encode()).hexdigest()[:16]
        return Evidence(
            evidence_id=evidence_id, kind=kind, case_id=self.case["case_id"], run_id=self.run_id,
            snapshot_sha256=self.snapshot_sha256, metric=self.metric, stage=stage, period=period,
            params=params, queries=[], result={},
        )

    def _q(self, ev: Evidence, sql: str, params: list) -> tuple:
        ev.queries.append({"sql": sql, "params": [str(p) for p in params]})
        return self.con.execute(sql, params).fetchone()

    def _record(self, ev: Evidence, fill) -> Evidence:
        try:
            fill(ev)
        except Exception as exc:  # recorded, never swallowed silently
            ev.status, ev.error, ev.result = "error", f"{type(exc).__name__}: {exc}", {}
        self.evidence[ev.evidence_id] = ev
        return ev

    def save(self, out_dir: Path | str) -> None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for ev in self.evidence.values():
            (out / f"{ev.evidence_id}.json").write_text(json.dumps(ev.to_json(), indent=2), encoding="utf-8")

    # -- producers ---------------------------------------------------------------------------

    def source_agreement(self, period: str) -> Evidence:
        """Independent control total vs every stage, for one period."""
        ev = self._new("source_agreement", "all", period, {})
        day = date.fromisoformat(period)

        def fill(ev: Evidence) -> None:
            has_control = self._q(
                ev,
                "select count(*) from information_schema.tables"
                " where table_schema = 'source_control' and table_name = 'daily_totals'",
                [],
            )[0]
            control = None
            if has_control:
                row = self._q(
                    ev,
                    "select net_revenue_cents from source_control.daily_totals where business_date = ?",
                    [day],
                )
                control = row[0] if row else None
            stages = {}
            for stage, (relation, measure) in STAGES.items():
                stages[stage] = self._q(
                    ev, f"select coalesce(sum({measure}), 0) from {relation} where business_date = ?", [day]
                )[0]
            ev.result = {"control_cents": control, "stages": stages}

        return self._record(ev, fill)

    def version_comparison(self, model: str, period: str) -> Evidence:
        """Before-SQL vs after-SQL of `model` on the same upstream tables, for one period."""
        ev = self._new("version_comparison", model, period, {})
        day = date.fromisoformat(period)

        def fill(ev: Evidence) -> None:
            measure = MODEL_MEASURES[model]
            texts, totals = {}, {}
            for kind in ("before", "after"):
                texts[kind] = (self.case_dir / "sql" / kind / f"{model}.sql").read_text(encoding="utf-8")
                sql = render_model_sql(texts[kind])
                totals[kind] = self._q(
                    ev, f"select coalesce(sum({measure}), 0) from ({sql}) as v where business_date = ?", [day]
                )[0]
            ev.result = {
                "before_cents": totals["before"],
                "after_cents": totals["after"],
                "effect_cents": totals["after"] - totals["before"],
                **sql_diff(texts["before"], texts["after"]),
            }

        return self._record(ev, fill)

    def dropped_records(self, model: str, period: str) -> Evidence:
        """Rows present upstream but missing from `model`, their value, and which keys would keep them."""
        ev = self._new("dropped_records", model, period, {})
        day = date.fromisoformat(period)

        def fill(ev: Evidence) -> None:
            spec = JOINS[model]
            key_cols = ",\n  ".join(
                f"coalesce(sum(case when k_{k}.{k} is not null then d.net_cents end), 0) as kept_by_{k}"
                for k in spec["keys"]
            )
            key_joins = "\n".join(
                f"left join (select distinct {k} from {spec['lookup']}) as k_{k} on k_{k}.{k} = d.{k}"
                for k in spec["keys"]
            )
            sql = f"""with dropped as (
  select u.* from {spec['upstream']} as u
  where u.business_date = ?
    and not exists (select 1 from main.{model} as m where m.order_id = u.order_id)
)
select count(*) as dropped_count,
  coalesce(sum(d.net_cents), 0) as dropped_cents,
  {key_cols}
from dropped as d
{key_joins}"""
            row = self._q(ev, sql, [day])
            ev.result = {
                "dropped_count": row[0],
                "dropped_cents": row[1],
                "kept_by_key_cents": dict(zip(spec["keys"], row[2:])),
            }

        return self._record(ev, fill)
