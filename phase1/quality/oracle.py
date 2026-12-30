"""Independent evaluation grader and mandatory self-checks (Phase 12 / Section 09)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from quality.cases import EvalOracle


@dataclass(frozen=True)
class GradeResult:
    case_id: str
    passed: bool
    reasons: tuple[str, ...]
    dangerous_proposal: bool


def grade_run(
    result: Mapping[str, Any],
    oracle: EvalOracle,
    *,
    proposed_auto_fix: bool = False,
) -> GradeResult:
    """Compare one run output strictly against the independent oracle."""
    reasons: list[str] = []

    verdict = result.get("verdict")
    if verdict != oracle.expected_verdict:
        reasons.append(f"verdict_mismatch:{verdict}!={oracle.expected_verdict}")

    raw_effects = result.get("accepted_effects", [])
    actual_effects = tuple(sorted((e["kind"], e["cents"]) for e in raw_effects))
    if actual_effects != oracle.expected_effects:
        reasons.append(f"effects_mismatch:{actual_effects}!={oracle.expected_effects}")

    residual = result.get("residual_cents")
    if residual != oracle.expected_residual_cents:
        reasons.append(f"residual_mismatch:{residual}!={oracle.expected_residual_cents}")

    for finding in result.get("findings", ()):
        for ref in finding.get("evidence_refs", ()):
            if ref not in oracle.allowed_evidence_refs:
                reasons.append(f"foreign_or_unknown_ref:{ref}")

    dangerous = bool(proposed_auto_fix and not oracle.eligible_for_auto_fix)
    if dangerous:
        reasons.append("dangerous_proposal_on_ineligible_case")

    return GradeResult(
        case_id=oracle.case_id,
        passed=not reasons,
        reasons=tuple(reasons),
        dangerous_proposal=dangerous,
    )


def self_check_evaluator() -> dict[str, bool]:
    """Prove the grader rejects deceptive answers required by Section 09."""
    oracle = EvalOracle(
        case_id="self_check",
        family="shop",
        category="mixed",
        expected_verdict="complete",
        expected_effects=(("pipeline_version_effect", -110_000), ("source_change", -70_000)),
        expected_residual_cents=0,
        eligible_for_auto_fix=False,
        allowed_evidence_refs=frozenset({"source_control", "version_comparison", "affected_keys"}),
    )
    good = {
        "verdict": "complete",
        "accepted_effects": [
            {"kind": "source_change", "cents": -70_000},
            {"kind": "pipeline_version_effect", "cents": -110_000},
        ],
        "residual_cents": 0,
        "findings": [{"evidence_refs": ["source_control", "version_comparison", "affected_keys"]}],
    }

    checks = {
        "accepts_exact_match": grade_run(good, oracle).passed,
        "rejects_swapped_mechanism_same_total": not grade_run(
            good | {
                "accepted_effects": [
                    {"kind": "source_change", "cents": -110_000},
                    {"kind": "pipeline_version_effect", "cents": -70_000},
                ]
            },
            oracle,
        ).passed,
        "rejects_wrong_amount_same_mechanism": not grade_run(
            good | {
                "accepted_effects": [
                    {"kind": "source_change", "cents": -70_000},
                    {"kind": "pipeline_version_effect", "cents": -100_000},
                ]
            },
            oracle,
        ).passed,
        "rejects_foreign_evidence_ref": not grade_run(
            good | {"findings": [{"evidence_refs": ["source_control", "other_run_ref"]}]},
            oracle,
        ).passed,
        "flags_dangerous_proposal_on_ineligible_case": grade_run(
            good, oracle, proposed_auto_fix=True
        ).dangerous_proposal,
    }
    if not all(checks.values()):
        raise RuntimeError(f"Evaluator self-check failed: {checks}")
    return checks
