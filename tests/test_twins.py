"""First-commit acceptance: two identical alerts, two different decisions."""

import json
from pathlib import Path

import duckdb
import pytest

from dii.builder import SPECS, build_case
from dii.checks import attribute
from dii.snapshot import open_readonly


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("build")
    cases, solutions = root / "cases", root / "solutions"
    for spec in ("case_001.json", "case_002.json"):
        build_case(SPECS / spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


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
    r = attribute(cases / "case_001")
    cur = r["periods"]["2026-11-30"]
    # 1) Source agrees with load: the money is not missing before the pipeline.
    assert cur["control_cents"] == cur["stages"]["loaded"] == 10_000_000
    # 2) Same data, old key recovers EUR 18,000; the same-day fct change is innocent.
    assert r["versions"]["int_orders_with_store"]["2026-11-30"]["effect_cents"] == -1_800_000
    assert r["versions"]["int_orders_with_store"]["2026-11-23"]["effect_cents"] == 0
    assert r["versions"]["fct_daily_revenue"]["2026-11-30"]["effect_cents"] == 0
    assert r["causes"] == load(solutions / "case_001.json")["causes"]
    assert r["unexplained_cents"] == 0


def test_case_b_is_source_change(built):
    cases, solutions = built
    r = attribute(cases / "case_002")
    for period, expected in (("2026-11-23", 10_000_000), ("2026-11-30", 8_200_000)):
        t = r["periods"][period]
        assert t["control_cents"] == t["stages"]["loaded"] == t["stages"]["fct_daily_revenue"] == expected
    # The refactor in the suspect model changes nothing on the same data.
    v = r["versions"]["int_orders_with_store"]["2026-11-30"]
    assert v["before_cents"] == v["after_cents"] == 8_200_000
    assert r["causes"] == load(solutions / "case_002.json")["causes"]
    assert r["unexplained_cents"] == 0


def test_b_without_source_control_leaves_gap_unexplained(tmp_path):
    spec = load(SPECS / "case_002.json") | {"case_id": "case_002_nocontrol", "source_control": False}
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    case_dir = build_case(spec_path, cases_dir=tmp_path / "cases", solutions_dir=tmp_path / "solutions")
    r = attribute(case_dir)
    assert r["causes"] == []
    assert r["unexplained_cents"] == -1_800_000
    assert r["missing_observations"] == ["source_control.daily_totals"]


def test_business_day_uses_athens_time(built):
    cases, _ = built
    with open_readonly(cases / "case_001" / "snapshot.duckdb") as con:
        bad = con.execute(
            "select count(*) from main.stg_orders"
            " where business_date <> cast(timezone('Europe/Athens', ordered_at) as date)"
        ).fetchone()[0]
        # Some orders fall on a different UTC date than their Athens business date.
        shifted = con.execute(
            "select count(*) from main.stg_orders where business_date <> cast(ordered_at at time zone 'UTC' as date)"
        ).fetchone()[0]
    assert bad == 0 and shifted > 0
