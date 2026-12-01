"""The two SQL checks of the first commit.

1. source_agreement  - per period: independent control total vs loaded vs each pipeline stage.
2. compare_versions  - per changed model: before-SQL vs after-SQL on the same snapshot data.

`attribute` combines them into amounts per cause. It is deterministic code, not an agent:
it is the baseline the agents will later be judged against.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import duckdb

from dii.snapshot import open_readonly, render_model_sql

# stage -> (relation, measure column). Order = lineage order.
STAGES = {
    "loaded": ("main.stg_orders", "net_cents"),
    "int_orders_with_store": ("main.int_orders_with_store", "net_cents"),
    "fct_daily_revenue": ("main.fct_daily_revenue", "net_revenue_cents"),
}
MODEL_MEASURES = {name: measure for name, (_, measure) in STAGES.items() if name != "loaded"}


@dataclass
class PeriodTotals:
    period: str
    control_cents: int | None  # None = no independent observation exists
    stages: dict[str, int]

    @property
    def load_gap_cents(self) -> int | None:
        """control - loaded. Positive = rows missing after load."""
        if self.control_cents is None:
            return None
        return self.control_cents - self.stages["loaded"]


@dataclass
class VersionComparison:
    model: str
    period: str
    before_cents: int
    after_cents: int

    @property
    def effect_cents(self) -> int:
        return self.after_cents - self.before_cents


def _has_table(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> bool:
    return bool(
        con.execute(
            "select count(*) from information_schema.tables where table_schema = ? and table_name = ?",
            [schema, table],
        ).fetchone()[0]
    )


def source_agreement(con: duckdb.DuckDBPyConnection, period: str) -> PeriodTotals:
    day = date.fromisoformat(period)
    control = None
    if _has_table(con, "source_control", "daily_totals"):
        row = con.execute(
            "select net_revenue_cents from source_control.daily_totals where business_date = ?", [day]
        ).fetchone()
        control = row[0] if row else None
    stages = {}
    for stage, (relation, measure) in STAGES.items():
        stages[stage] = con.execute(
            f"select coalesce(sum({measure}), 0) from {relation} where business_date = ?", [day]
        ).fetchone()[0]
    return PeriodTotals(period=period, control_cents=control, stages=stages)


def compare_versions(
    con: duckdb.DuckDBPyConnection, case_dir: Path, model: str, period: str
) -> VersionComparison:
    """Run both SQL versions of `model` against the same upstream tables of the snapshot."""
    measure = MODEL_MEASURES[model]
    day = date.fromisoformat(period)
    totals = {}
    for kind in ("before", "after"):
        sql = render_model_sql((case_dir / "sql" / kind / f"{model}.sql").read_text(encoding="utf-8"))
        totals[kind] = con.execute(
            f"select coalesce(sum({measure}), 0) from ({sql}) as v where business_date = ?", [day]
        ).fetchone()[0]
    return VersionComparison(model, period, totals["before"], totals["after"])


def attribute(case_dir: Path | str) -> dict:
    """Amount of the alert delta per cause, from the two checks only."""
    case_dir = Path(case_dir)
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    alert = case["alert"]
    base, cur = alert["baseline_period"], alert["current_period"]

    with open_readonly(case_dir / case["snapshot"]) as con:
        totals = {p: source_agreement(con, p) for p in (base, cur)}
        versions = {
            d["model"]: {p: compare_versions(con, case_dir, d["model"], p) for p in (base, cur)}
            for d in case["deployments"]
        }

    causes = []
    have_control = all(totals[p].control_cents is not None for p in (base, cur))
    if have_control:
        source_change = totals[cur].control_cents - totals[base].control_cents
        if source_change:
            causes.append({"claim_type": "source_change", "stage": "source", "amount_cents": source_change})
        load_effect = -(totals[cur].load_gap_cents - totals[base].load_gap_cents)
        if load_effect:
            causes.append({"claim_type": "load_loss", "stage": "loaded", "amount_cents": load_effect})

    for model, by_period in versions.items():
        effect = by_period[cur].effect_cents - by_period[base].effect_cents
        if effect:
            causes.append({"claim_type": "pipeline_change", "stage": model, "amount_cents": effect})

    unexplained = alert["delta_cents"] - sum(c["amount_cents"] for c in causes)
    missing = [] if have_control else ["source_control.daily_totals"]
    return {
        "case_id": case["case_id"],
        "alert": alert,
        "periods": {p: {**asdict(t), "load_gap_cents": t.load_gap_cents} for p, t in totals.items()},
        "versions": {
            m: {p: {**asdict(v), "effect_cents": v.effect_cents} for p, v in bp.items()}
            for m, bp in versions.items()
        },
        "causes": causes,
        "unexplained_cents": unexplained,
        "missing_observations": missing,
    }


def _eur(cents: int | None) -> str:
    return "n/a" if cents is None else f"{cents / 100:>12,.2f}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the two SQL checks on built cases.")
    parser.add_argument("cases", nargs="+", type=Path, help="case directories, e.g. cases/case_001")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    for case_dir in args.cases:
        r = attribute(case_dir)
        if args.json:
            print(json.dumps(r, indent=2))
            continue
        a = r["alert"]
        print(f"\n== {r['case_id']}: {a['metric']} {_eur(a['baseline_cents']).strip()} -> "
              f"{_eur(a['observed_cents']).strip()} EUR (delta {_eur(a['delta_cents']).strip()})")
        print("  1) source agreement")
        for p, t in r["periods"].items():
            stages = "  ".join(f"{k}={_eur(v).strip()}" for k, v in t["stages"].items())
            print(f"     {p}: control={_eur(t['control_cents']).strip()}  {stages}")
        print("  2) same data, before vs after SQL")
        for m, bp in r["versions"].items():
            for p, v in bp.items():
                print(f"     {m} @ {p}: before={_eur(v['before_cents']).strip()}  "
                      f"after={_eur(v['after_cents']).strip()}  effect={_eur(v['effect_cents']).strip()}")
        print("  => causes:")
        for c in r["causes"]:
            print(f"     {c['claim_type']:<16} {c['stage']:<24} {_eur(c['amount_cents'])}")
        print(f"     {'unexplained':<41} {_eur(r['unexplained_cents'])}")
        if r["missing_observations"]:
            print(f"     missing: {', '.join(r['missing_observations'])}")


if __name__ == "__main__":
    main()
