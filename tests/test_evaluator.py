"""Section 2 completion test: what counts as sufficient proof.

- A claim with the correct amount and an existing evidence_id, but from the wrong period or stage,
  is rejected.
- Two different valid proofs of the same cause are both accepted.
"""

import dataclasses

import pytest

from dii.claims import Claim, Report, evaluate, render
from dii.evidence import Investigation

BASE, CUR = "2026-11-23", "2026-11-30"
INT, FCT = "int_orders_with_store", "fct_daily_revenue"
LOSS = -1_800_000


@pytest.fixture(scope="module")
def case_a(built):
    """Everything an investigator could observe in case_001, including off-period observations."""
    cases, _ = built
    with Investigation(cases / "case_001") as inv:
        ids = {
            "st": [inv.source_totals(p).evidence_id for p in (BASE, CUR)],
            "stages": [inv.stage_totals(p).evidence_id for p in (BASE, CUR)],
            "diff_int": [inv.model_diff(INT).evidence_id],
            "diff_fct": [inv.model_diff(FCT).evidence_id],
            "vc_int": [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)],
            "vc_fct": [inv.version_comparison(FCT, p).evidence_id for p in (BASE, CUR)],
            "ji_int": [inv.join_inspection(INT, p).evidence_id for p in (BASE, CUR)],
            # Same model, a period the alert is not about. Its effect is 0, so the amount still adds up.
            "vc_int_wrong_base": [inv.version_comparison(INT, p).evidence_id for p in ("2026-11-16", CUR)],
        }
    return inv, ids


def report_for(inv: Investigation, *claims: Claim, **overrides) -> Report:
    alert = inv.case["alert"]
    r = Report(
        case_id=inv.case["case_id"], run_id=inv.run_id, snapshot_sha256=inv.snapshot_sha256,
        metric=inv.metric, periods={"baseline": BASE, "current": CUR},
        delta_cents=alert["delta_cents"], claims=list(claims),
    )
    return dataclasses.replace(r, **overrides)


def judge(inv, *claims, evidence=None, **overrides):
    report = report_for(inv, *claims, **overrides)
    return evaluate(report, evidence or inv.evidence, inv.case, inv.snapshot_sha256)


# -- two different valid proofs of the same cause ------------------------------------------------


def test_proof_by_isolating_the_key_change(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int"]))
    assert ev.verdicts[0].accepted, ev.verdicts[0].reasons
    assert ev.verdicts[0].proof == "isolated_join_key_change"
    assert ev.status == "fully_explained" and ev.unexplained_cents == 0


def test_proof_by_identifying_dropped_records(case_a):
    inv, ids = case_a
    cur = inv.evidence[ids["ji_int"][1]].result
    # Every dropped order would have been kept by store_id and is unmatched by store_code.
    assert cur["dropped_cents"] == 1_800_000
    assert cur["kept_by_key_cents"] == {"store_id": 1_800_000, "store_code": 0}
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["ji_int"]))
    assert ev.verdicts[0].accepted, ev.verdicts[0].reasons
    assert ev.verdicts[0].proof == "identified_dropped_records"


def test_both_proofs_in_one_report_are_not_double_counted(case_a):
    inv, ids = case_a
    ev = judge(
        inv,
        Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int"]),
        Claim("pipeline_join_change", INT, LOSS, ids["ji_int"]),
    )
    assert [v.accepted for v in ev.verdicts] == [True, False]
    assert "double count" in ev.verdicts[1].reasons[0]
    assert ev.explained_cents == LOSS and ev.unexplained_cents == 0


def test_versions_without_a_join_only_diff_prove_a_pipeline_change_not_a_join_change(case_a):
    inv, ids = case_a
    assert not judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["vc_int"])).verdicts[0].accepted
    v = judge(inv, Claim("pipeline_change", INT, LOSS, ids["vc_int"])).verdicts[0]
    assert v.accepted and v.proof == "version_isolation"


def test_red_herring_diff_is_not_join_only(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", FCT, LOSS, ids["diff_fct"] + ids["vc_fct"]))
    assert not ev.verdicts[0].accepted


# -- correct amount, existing evidence, wrong period or stage -----------------------------------


def test_rejects_evidence_from_wrong_period(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int_wrong_base"]))
    v = ev.verdicts[0]
    assert not v.accepted
    assert "2026-11-16" in v.reasons[0]


def test_rejects_right_evidence_attributed_to_wrong_stage(case_a):
    """The red herring: same-day change in fct_daily_revenue, claimed with the int model's evidence."""
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_change", FCT, LOSS, ids["vc_int"]))
    assert not ev.verdicts[0].accepted
    assert f"stage {FCT}" in ev.verdicts[0].reasons[0]
    ev = judge(inv, Claim("pipeline_join_change", FCT, LOSS, ids["diff_int"] + ids["vc_int"]))
    assert not ev.verdicts[0].accepted


def test_rejects_red_herring_with_its_own_evidence(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_change", FCT, LOSS, ids["vc_fct"]))
    assert not ev.verdicts[0].accepted
    assert "agree on the same data" in ev.verdicts[0].reasons[0]


def test_rejects_stage_difference_as_version_difference(case_a):
    """int is EUR 18,000 below loaded, but that alone does not show the SQL change caused it."""
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["stages"]))
    assert not ev.verdicts[0].accepted


def test_rejects_source_change_when_source_agrees(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("source_change", "source", LOSS, ids["st"]))
    assert not ev.verdicts[0].accepted
    assert "amount" in ev.verdicts[0].reasons[0]


def test_rejects_wrong_amount(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, -1_700_000, ids["diff_int"] + ids["vc_int"]))
    assert not ev.verdicts[0].accepted


def test_rejects_unknown_or_missing_evidence(case_a):
    inv, _ = case_a
    assert not judge(inv, Claim("pipeline_join_change", INT, LOSS, ["ev_doesnotexist"])).verdicts[0].accepted
    assert not judge(inv, Claim("pipeline_join_change", INT, LOSS, [])).verdicts[0].accepted


def test_rejects_evidence_from_another_case(case_a, built):
    """case_002 has the same alert, metric and periods; its evidence still cannot prove case_001."""
    inv, _ = case_a
    cases, _ = built
    with Investigation(cases / "case_002") as other:
        foreign = [other.version_comparison(INT, p) for p in (BASE, CUR)]
    pool = {**inv.evidence, **{e.evidence_id: e for e in foreign}}
    ev = judge(inv, Claim("pipeline_change", INT, LOSS, [e.evidence_id for e in foreign]), evidence=pool)
    assert not ev.verdicts[0].accepted
    assert "case_id" in ev.verdicts[0].reasons[0]


def test_rejects_report_bound_to_another_run(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int"]), run_id="some-other-run")
    assert ev.status == "rejected_report" and not ev.verdicts[0].accepted


def test_rejects_report_for_other_periods(case_a):
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int_wrong_base"]),
               periods={"baseline": "2026-11-16", "current": CUR})
    assert ev.status == "rejected_report"


# -- insufficient evidence and prose ------------------------------------------------------------


def test_insufficient_evidence_must_name_a_really_missing_observation(case_a):
    inv, ids = case_a
    claim = Claim("insufficient_evidence", "loaded", 0, ids["st"],
                  missing_observation="source_control.daily_totals",
                  compatible_explanations=["source_change", "load_loss"])
    ev = judge(inv, claim)
    assert not ev.verdicts[0].accepted
    assert "not actually missing" in ev.verdicts[0].reasons[0]


def test_prose_contains_only_accepted_claims(case_a):
    inv, ids = case_a
    ev = judge(
        inv,
        Claim("pipeline_join_change", INT, LOSS, ids["diff_int"] + ids["vc_int"]),
        Claim("pipeline_change", FCT, LOSS, ids["vc_fct"]),  # rejected red herring
    )
    text = render(ev, inv.case["alert"])
    assert INT in text and FCT not in text
    assert "1 ισχυρισμοί απορρίφθηκαν" in text
    assert "Ανεξήγητο υπόλοιπο: €0,00" in text


def test_evidence_is_reproducible_from_its_record(case_a):
    """Anyone can re-run the stored SQL with the stored params on the same snapshot."""
    from datetime import date

    from dii.snapshot import open_readonly

    inv, ids = case_a
    e = inv.evidence[ids["ji_int"][1]]
    q = next(q for q in e.queries if "dropped_cents" in q["sql"])
    with open_readonly(inv.snapshot_path) as con:
        row = con.execute(q["sql"], [date.fromisoformat(p["value"]) for p in q["params"]]).fetchone()
    assert row[1] == e.result["dropped_cents"] == 1_800_000


def test_rejects_a_ruled_out_cause_submitted_as_a_zero_claim(case_a):
    """Source and load agree, so load_loss is ruled out; claiming it as a cause of EUR 0 is rejected."""
    inv, ids = case_a
    ev = judge(inv, Claim("pipeline_join_change", INT, None, ids["diff_int"] + ids["vc_int"]),
               Claim("load_loss", "loaded", None, ids["st"]))
    assert [v.accepted for v in ev.verdicts] == [True, False]
    assert "explains 0" in ev.verdicts[1].reasons[0]
    assert ev.status == "fully_explained"


def test_grader_distinguishes_cause_from_evidence(case_a, built):
    from dii.grading import grade, load_solution

    inv, ids = case_a
    solution = load_solution(built[1], "case_001")
    invalid = Claim("pipeline_join_change", INT, None, ["unknown-evidence"])
    scored = grade(judge(inv, invalid), solution)
    assert scored["cause_set_correct"] and scored["diagnosis_correct"]
    assert not scored["evidence_valid"] and not scored["evidence_complete"] and not scored["success"]

    valid = Claim("pipeline_join_change", INT, None, ids["diff_int"] + ids["vc_int"])
    scored = grade(judge(inv, valid, invalid), solution)
    assert scored["success"] and scored["evidence_complete"] and not scored["evidence_valid"]
    assert scored["rejected_claims"] == 1

    empty = grade(judge(inv), solution)
    assert empty["empty_submission"] and empty["evidence_valid"] is None
    assert empty["abstention_correct"] is None and empty["false_abstention"] is False
    assert empty["attribution_error_cents"] == abs(LOSS)


def test_grader_detects_attribution_errors_that_cancel():
    from dii.grading import attribution_error

    expected = {("source_change", "source", -700_000), ("pipeline_join_change", INT, -1_100_000)}
    actual = {("source_change", "source", -1_000_000), ("pipeline_join_change", INT, -800_000)}
    assert sum(cents for _, _, cents in expected) == sum(cents for _, _, cents in actual)
    assert attribution_error(actual, expected) == 600_000


def test_grader_recognizes_proven_missing_source(built):
    from dii.baseline import investigate
    from dii.grading import grade, load_solution

    cases, solutions = built
    with Investigation(cases / "case_003") as inv:
        report = investigate(inv)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
    solution = load_solution(solutions, "case_003")
    scored = grade(ev, solution)
    assert scored["success"] and scored["abstention_correct"] and scored["evidence_complete"]
    assert scored["false_abstention"] is None
    assert not grade(judge(inv), solution)["abstention_correct"]
