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
    gap_named = all(m in named_missing for m in solution.get("expected_missing", []))

    diagnosis_correct = submitted == {(t, s) for t, s, _ in expected} and gap_named
    success = (
        ev.status != "rejected_report"
        and accepted == expected
        and ev.unexplained_cents == solution["unexplained_cents"]
        and gap_named
    )
    expected_explained = sum(a for _, _, a in expected)
    return {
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
