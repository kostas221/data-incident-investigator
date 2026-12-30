"""Section 3 completion test.

- Another person reproduces every amount from its evidence_id (replay of the stored record).
- The system distinguishes a measured zero, absent data and a failed execution.
"""

import json
import shutil

import pytest

from dii.baseline import investigate_case
from dii.claims import Claim, Report, evaluate
from dii.evidence import Evidence, Investigation
from dii.evidence_cli import replay
from dii.tools import TOOL_SPECS, Toolbox

BASE, CUR = "2026-11-23", "2026-11-30"
INT, FCT = "int_orders_with_store", "fct_daily_revenue"


@pytest.fixture
def tools_a(built):
    cases, _ = built
    with Investigation(cases / "case_001") as inv:
        yield Toolbox(inv)


def one_claim_report(inv: Investigation, claim: Claim) -> Report:
    return Report(inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
                  {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"], [claim])


def test_every_tool_returns_observation_and_existing_evidence_ids(tools_a):
    calls = {
        "compare_metric": {},
        "check_source_totals": {},
        "inspect_join": {"model": INT},
        "get_lineage_and_runs": {"model": INT},
        "get_model_diff": {"model": INT},
        "compare_model_versions": {"model": INT},
    }
    assert set(calls) == {s["name"] for s in TOOL_SPECS}
    for name, args in calls.items():
        out = tools_a.call(name, args)
        assert out["status"] == "ok", (name, out)
        assert out["evidence_ids"] and all(e in tools_a.inv.evidence for e in out["evidence_ids"])
        assert out["observation"]


def test_compare_metric_locates_the_stage(built):
    cases, _ = built
    first = {}
    for case_id in ("case_001", "case_002"):
        with Investigation(cases / case_id) as inv:
            first[case_id] = Toolbox(inv).compare_metric()["observation"]["first_stage_where_change_appears"]
    assert first == {"case_001": INT, "case_002": "loaded"}


def test_inspect_join_identifies_the_dropped_orders(tools_a):
    obs = tools_a.inspect_join(INT)["observation"]
    cur, base = obs[CUR], obs[BASE]
    assert cur["dropped_cents"] == cur["upstream_cents"] - cur["downstream_cents"] == 1_800_000
    assert cur["kept_by_key_cents"] == {"store_id": 1_800_000, "store_code": 0}
    assert len(cur["dropped_sample"]) == 10 and cur["duplicated_rows"] == 0
    assert base["dropped_cents"] == 0 and base["status"] == "ok"  # measured zero


def test_lineage_and_runs_come_from_the_dbt_artifacts(tools_a):
    obs = tools_a.get_lineage_and_runs(INT)["observation"]
    assert obs["parents"] == ["model.dii.stg_orders", "model.dii.stg_stores"]
    assert "source.dii.shop.orders" in obs["upstream"]
    assert obs["children"] == [
        "model.dii.fct_daily_revenue",
        "test.dii.assert_store_join_preserves_orders",
    ]
    assert obs["run"]["status"] == "success"
    assert obs["run"]["invocation_id"] == tools_a.inv.run_id
    assert obs["row_count_in_snapshot"] > 0


def test_model_diff_shows_the_key_change(tools_a):
    obs = tools_a.get_model_diff(INT)["observation"]
    assert obs["join_only"] is True
    assert obs["changed_lines"] == ["- on o.store_id = s.store_id", "+ on o.store_code = s.store_code"]
    assert "-    on o.store_id = s.store_id" in obs["unified_diff"]


# -- measured zero vs absent data vs failed execution ------------------------------------------


def test_measured_zero(tools_a):
    out = tools_a.compare_model_versions(FCT)
    assert out["status"] == "ok"
    assert out["observation"][CUR]["effect_cents"] == 0
    assert out["observation"][CUR]["after_rows"] == 1


def test_absent_data_for_a_period(tools_a):
    out = tools_a.compare_metric(["2026-10-01"])
    assert out["status"] == "no_data"
    assert out["missing"] == ["rows for business_date 2026-10-01"]
    assert tools_a.inspect_join(INT, ["2026-10-01"])["status"] == "no_data"


def test_absent_source_control_still_measures_the_load(built):
    cases, _ = built
    with Investigation(cases / "case_002_nocontrol") as inv:
        out = Toolbox(inv).check_source_totals()
    assert out["status"] == "no_data" and out["missing"] == ["source_control.daily_totals"]
    assert out["observation"][CUR]["control_cents"] is None
    assert out["observation"][CUR]["loaded_cents"] == 8_200_000


def test_absent_deployment(built):
    cases, _ = built
    with Investigation(cases / "case_002") as inv:
        tb = Toolbox(inv)
        assert tb.get_model_diff(FCT)["status"] == "no_data"
        assert tb.compare_model_versions(FCT)["status"] == "no_data"


def test_failed_execution_is_recorded_not_raised(built, tmp_path):
    cases, _ = built
    case_dir = tmp_path / "case_001"
    shutil.copytree(cases / "case_001", case_dir)
    (case_dir / "sql" / "after" / f"{INT}.sql").write_text(
        "select o.order_id, o.business_date, o.net_cents from {{ ref('stg_orders') }} as o"
        " join {{ ref('no_such_model') }} as x on o.store_id = x.store_id",
        encoding="utf-8",
    )
    with Investigation(case_dir) as inv:
        tb = Toolbox(inv)
        out = tb.compare_model_versions(INT)
        assert out["status"] == "error" and "no_such_model" in out["errors"][0]
        assert tb.inspect_join(FCT)["status"] == "error"
        assert tb.call("drop_table", {})["status"] == "error"
        # A claim citing failed evidence is rejected, whatever its amount.
        report = one_claim_report(inv, Claim("pipeline_change", INT, -1_800_000, out["evidence_ids"]))
        v = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256).verdicts[0]
    assert not v.accepted and "failed" in v.reasons[0]


def test_source_change_cannot_rest_on_absent_control(built):
    cases, _ = built
    with Investigation(cases / "case_002_nocontrol") as inv:
        ids = Toolbox(inv).check_source_totals()["evidence_ids"]
        report = one_claim_report(inv, Claim("source_change", "source", -1_800_000, ids))
        v = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256).verdicts[0]
    assert not v.accepted and "no data" in v.reasons[0]


# -- reproducibility ------------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", ["case_001", "case_002", "case_002_nocontrol"])
def test_every_evidence_record_replays_from_disk(built, tmp_path, case_id):
    """Save, reload from JSON as a stranger would, replay against the snapshot."""
    cases, _ = built
    _, evidence, _, _ = investigate_case(cases / case_id)
    assert evidence
    for e in evidence.values():
        path = tmp_path / f"{e.evidence_id}.json"
        path.write_text(json.dumps(e.to_json()), encoding="utf-8")
        loaded = Evidence.from_json(json.loads(path.read_text(encoding="utf-8")))
        assert replay(loaded, cases / case_id) == [], e.evidence_id


def test_evidence_ids_are_deterministic(built):
    cases, _ = built
    _, first, _, _ = investigate_case(cases / "case_001")
    _, second, _, _ = investigate_case(cases / "case_001")
    assert list(first) == list(second)


def test_replay_detects_tampering_and_wrong_snapshot(built):
    cases, _ = built
    _, evidence, _, _ = investigate_case(cases / "case_001")
    e = next(e for e in evidence.values() if e.kind == "version_comparison" and e.period == CUR)
    tampered = Evidence.from_json(json.loads(json.dumps(e.to_json())))
    tampered.queries[-1]["rows"] = [[10_000_000, 400]]
    assert any("query 2" in p for p in replay(tampered, cases / "case_001"))
    assert "does not have sha256" in replay(e, cases / "case_002")[0]
