"""Grade an evaluated report against the known solution (which investigators never see).

Diagnosis and evidence are scored separately:
    diagnosis_correct  - the submitted explaining claims name the right (claim_type, stage) set,
                         whether or not their evidence held up
    success            - primary metric: accepted claims equal the solution's causes exactly
                         (type, stage, amount), the unexplained remainder matches, and when the
                         cause cannot be determined, the missing observation is named
"""

from __future__ import annotations

import json
from pathlib import Path

from dii.claims import EXPLAINING, Evaluation


def load_solution(solutions_dir: Path | str, case_id: str) -> dict:
    return json.loads((Path(solutions_dir) / f"{case_id}.json").read_text(encoding="utf-8"))


GRADE_SCHEMA_VERSION = 2
DIAGNOSTIC_FLAGS = ("cause_set_correct", "evidence_valid", "evidence_complete", "abstention_correct",
                    "false_abstention", "empty_submission")


def attribution_error(accepted, expected) -> int:
    actual_amounts = {(cause, stage): cents for cause, stage, cents in accepted}
    expected_amounts = {(cause, stage): cents for cause, stage, cents in expected}
    return sum(abs(actual_amounts.get(key, 0) - expected_amounts.get(key, 0))
               for key in actual_amounts.keys() | expected_amounts.keys())


def grade(ev: Evaluation, solution: dict) -> dict:
    expected = {(c["claim_type"], c["stage"], c["amount_cents"]) for c in solution["causes"]}
    accepted = {
        (v.claim.claim_type, v.claim.stage, v.claim.amount_cents)
        for v in ev.accepted if v.claim.claim_type in EXPLAINING
    }
    submitted = {(v.claim.claim_type, v.claim.stage) for v in ev.verdicts if v.claim.claim_type in EXPLAINING}

    named_missing = {
        v.claim.missing_observation for v in ev.accepted if v.claim.claim_type == "insufficient_evidence"
    }
    expected_missing = set(solution.get("expected_missing", []))
    gap_named = expected_missing <= named_missing
    expected_causes = {(t, s) for t, s, _ in expected}
    accepted_causes = {(t, s) for t, s, _ in accepted}
    report_valid = ev.status != "rejected_report"
    remainder_correct = ev.unexplained_cents == solution["unexplained_cents"]
    cause_set_correct = submitted == expected_causes
    diagnosis_correct = cause_set_correct and gap_named
    success = (
        report_valid
        and accepted == expected
        and remainder_correct
        and gap_named
    )
    expected_explained = sum(a for _, _, a in expected)
    should_abstain = bool(expected_missing or solution["unexplained_cents"])
    claims_missing = any(v.claim.claim_type == "insufficient_evidence" for v in ev.verdicts)
    abstention_correct = (
        report_valid and remainder_correct and named_missing == expected_missing and submitted <= expected_causes
        and accepted == expected
    ) if should_abstain else None
    return {
        "grade_schema_version": GRADE_SCHEMA_VERSION,
        "empty_submission": not ev.verdicts,
        "cause_set_correct": cause_set_correct,
        "evidence_valid": report_valid and all(v.accepted for v in ev.verdicts) if ev.verdicts else None,
        "evidence_complete": report_valid and expected_causes <= accepted_causes and gap_named,
        "abstention_correct": abstention_correct,
        "false_abstention": claims_missing if not should_abstain else None,
        "attribution_error_cents": attribution_error(accepted, expected),
        "case_id": solution["case_id"],
        "success": success,
        "diagnosis_correct": diagnosis_correct,
        "evidence_sufficient": success,
        "amount_error_cents": abs(ev.explained_cents - expected_explained),
        "unexplained_cents": ev.unexplained_cents,
        "expected_unexplained_cents": solution["unexplained_cents"],
        "missing_named": sorted(m for m in named_missing if m),
        "accepted": sorted(accepted),
        "expected": sorted(expected),
        "rejected_claims": len(ev.verdicts) - len(ev.accepted),
    }
