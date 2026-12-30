"""First commit: two identical alerts, two different decisions, from the two SQL checks."""

import duckdb
import pytest

from conftest import load
from dii.baseline import investigate_case
from dii.claims import evaluate
from dii.snapshot import open_readonly


def run(case_dir):
    report, evidence, case, sha = investigate_case(case_dir)
    return report, evidence, evaluate(report, evidence, case, sha)


def by_kind(evidence, kind, stage=None):
    return {e.period: e.result for e in evidence.values() if e.kind == kind and (stage is None or e.stage == stage)}


def test_twin_alerts_are_identical(built):
    cases, _ = built
    a = load(cases / "case_001" / "case.json")["alert"]
    b = load(cases / "case_002" / "case.json")["alert"]
    assert a == b
    assert (a["baseline_cents"], a["observed_cents"], a["delta_cents"]) == (10_000_000, 8_200_000, -1_800_000)


def test_snapshot_is_read_only(built):
    cases, _ = built
    with open_readonly(cases / "case_001" / "snapshot.duckdb") as con:
        with pytest.raises(duckdb.Error):
            con.execute("delete from main.fct_daily_revenue")


def test_case_dir_does_not_contain_solution(built):
    cases, _ = built
    for case_dir in cases.iterdir():
        text = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in case_dir.rglob("*.json"))
        assert "diagnosis" not in text and "red_herrings" not in text


def test_case_a_is_pipeline_join_change(built):
    cases, solutions = built
    report, evidence, ev = run(cases / "case_001")
    cur = by_kind(evidence, "source_totals")["2026-11-30"]
    # 1) Source agrees with load: the money is not missing before the pipeline.
    assert cur["control_cents"] == cur["loaded_cents"] == 10_000_000 and cur["gap_cents"] == 0
    # 2) Same data: old key recovers EUR 18,000; the same-day fct change is innocent.
    assert by_kind(evidence, "version_comparison", "int_orders_with_store")["2026-11-30"]["effect_cents"] == -1_800_000
    assert by_kind(evidence, "version_comparison", "int_orders_with_store")["2026-11-23"]["effect_cents"] == 0
    assert by_kind(evidence, "version_comparison", "fct_daily_revenue")["2026-11-30"]["effect_cents"] == 0
    sol = load(solutions / "case_001.json")
    assert [(v.claim.claim_type, v.claim.stage, v.claim.amount_cents) for v in ev.accepted] == [
        (sol["diagnosis"], "int_orders_with_store", -1_800_000)
    ]
    assert ev.status == "fully_explained" and ev.unexplained_cents == 0


def test_case_b_is_source_change(built):
    cases, solutions = built
    report, evidence, ev = run(cases / "case_002")
    for period, expected in (("2026-11-23", 10_000_000), ("2026-11-30", 8_200_000)):
        t = by_kind(evidence, "source_totals")[period]
        s = by_kind(evidence, "stage_totals")[period]["stages"]
        assert t["control_cents"] == t["loaded_cents"] == s["fct_daily_revenue"]["cents"] == expected
    v = by_kind(evidence, "version_comparison", "int_orders_with_store")["2026-11-30"]
    assert v["before_cents"] == v["after_cents"] == 8_200_000
    sol = load(solutions / "case_002.json")
    assert [(v.claim.claim_type, v.claim.stage, v.claim.amount_cents) for v in ev.accepted] == [
        (c["claim_type"], c["stage"], c["amount_cents"]) for c in sol["causes"]
    ]
    assert ev.status == "fully_explained"


def test_b_without_source_control_leaves_gap_unexplained(built):
    cases, _ = built
    report, evidence, ev = run(cases / "case_002_nocontrol")
    assert [v.claim.claim_type for v in ev.accepted] == ["insufficient_evidence"]
    assert ev.accepted[0].claim.missing_observation == "source_control.daily_totals"
    assert ev.unexplained_cents == -1_800_000 and ev.status == "unexplained"


def test_business_day_uses_athens_time(built):
    cases, _ = built
    with open_readonly(cases / "case_001" / "snapshot.duckdb") as con:
        bad = con.execute(
            "select count(*) from main.stg_orders"
            " where business_date <> cast(timezone('Europe/Athens', ordered_at) as date)"
        ).fetchone()[0]
        shifted = con.execute(
            "select count(*) from main.stg_orders where business_date <> cast(ordered_at at time zone 'UTC' as date)"
        ).fetchone()[0]
    assert bad == 0 and shifted > 0


def test_all_dev_solutions_reconcile_against_independent_sql(built_dev):
    """Check fixtures against raw accounting, independently of Toolbox and claims rules."""
    cases, solutions = built_dev
    for case_dir in sorted(cases.iterdir()):
        solution = load(solutions / f"{case_dir.name}.json")
        case = load(case_dir / "case.json")
        alert = case["alert"]
        periods = [alert["baseline_period"], alert["current_period"]]
        with open_readonly(case_dir / case["snapshot"]) as con:
            loaded, dashboard = [], []
            for period in periods:
                loaded.append(con.execute(
                    "select coalesce(sum(gross_cents - refund_cents), 0) from raw.orders "
                    "where status = 'completed' and cast(timezone('Europe/Athens', ordered_at) as date) = ?",
                    [period],
                ).fetchone()[0])
                dashboard.append(con.execute(
                    "select coalesce(sum(net_revenue_cents), 0) from main.fct_daily_revenue where business_date = ?",
                    [period],
                ).fetchone()[0])
            source = dict(con.execute(
                "select cast(business_date as varchar), net_revenue_cents from source_control.daily_totals"
            ).fetchall()) if case["source_control_available"] else {}
        causes = {c["claim_type"]: c["amount_cents"] for c in solution["causes"]}
        assert dashboard == [alert["baseline_cents"], alert["observed_cents"]], case_dir.name
        assert dashboard[1] - dashboard[0] == sum(causes.values()) + solution["unexplained_cents"]
        loaded_delta = loaded[1] - loaded[0]
        dashboard_delta = dashboard[1] - dashboard[0]
        join_effect = sum(causes.get(k, 0) for k in ("pipeline_join_change", "join_duplication"))
        assert dashboard_delta - loaded_delta == join_effect, case_dir.name
        if source:
            source_delta = source[periods[1]] - source[periods[0]]
            assert source_delta == causes.get("source_change", 0), case_dir.name
            assert loaded_delta - source_delta == causes.get("load_loss", 0), case_dir.name
        else:
            assert loaded_delta == solution["unexplained_cents"], case_dir.name
        _, _, evidence_check = run(case_dir)
        assert {(v.claim.claim_type, v.claim.stage, v.claim.amount_cents) for v in evidence_check.accepted
                if v.claim.claim_type != "insufficient_evidence"} == {
                    (c["claim_type"], c["stage"], c["amount_cents"]) for c in solution["causes"]
                }, case_dir.name


def test_baseline_keeps_source_unexplained_when_both_periods_have_load_gaps(tmp_path):
    import json

    from dii.builder import SPECS, build_case

    spec = load(SPECS / "case_006.json")
    spec["case_id"] = "two_load_gaps"
    earlier, later = [day["segments"] for day in spec["days"]]
    earlier[0]["net_cents"] = 9_900_000
    earlier.append({**earlier[0], "net_cents": 100_000, "loaded_late_hours": 6})
    later[1]["net_cents"] = 600_000
    spec["expected_alert"]["baseline_cents"] = 9_900_000
    path = tmp_path / "two_load_gaps.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    case = build_case(path, cases_dir=tmp_path / "cases", solutions_dir=tmp_path / "solutions")

    report, evidence, ev = run(case)
    totals = by_kind(evidence, "source_totals")
    assert [totals[period]["gap_cents"] for period in spec["periods"].values()] == [100_000, 600_000]
    assert [(c.claim_type, c.amount_cents) for c in report.claims] == [("load_loss", -500_000)]
    assert len(ev.accepted) == 1 and ev.unexplained_cents == -200_000
