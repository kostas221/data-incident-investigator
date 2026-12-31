"""Independent evaluation grader and mandatory self-checks (Phase 12 / Section 09)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EvalOracle:
    case_id: str
    family: str
    category: str
    expected_verdict: str
    expected_effects: tuple[tuple[str, int], ...]
    expected_residual_cents: int
    eligible_for_auto_fix: bool
    allowed_evidence_refs: frozenset[str]
    affected: tuple = ()


LABELS_SHA256 = "99bc1b43de904d9049e5ebfcb791cd74e1fd3ad35b3f74709c58197f6f39995c"


def load_labels():
    return _load("labels.v2.json", LABELS_SHA256)


def live_labels(split):
    from quality.live import INPUTS, PILOT

    if split not in ("pilot", "comparison"):
        raise ValueError(split)
    labels = _load(
        "live.labels.json",
        "ad6b60ef2660e87c05c0f88ac92ba9fc7fe227c85793a3cdaec6c1c70cc83c43",
    )
    if set(labels) != set(INPUTS):
        raise ValueError("Missing or unexpected live label")
    return {k: v for k, v in labels.items() if (k in PILOT) == (split == "pilot")}


def _load(filename, expected):
    labels = {}
    text = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    if hashlib.sha256(text.encode()).hexdigest() != expected:
        raise ValueError(
            "Frozen labels changed. Review and version the evaluation protocol."
        )
    raw = json.loads(text)
    for uid, (
        category,
        verdict,
        source,
        code,
        residual,
        eligible,
        control,
        rows,
    ) in raw.items():
        effects = (("pipeline_version_effect", code), ("source_change", source))
        refs = {"affected_keys", "version_comparison"}
        if control:
            refs.add("source_control")
        labels[uid] = EvalOracle(
            uid,
            "shop" if uid.startswith("S") else "invoices",
            category,
            verdict,
            tuple(pair for pair in effects if pair[1] is not None),
            residual,
            eligible,
            frozenset(refs),
            tuple(sorted((tuple(k.split("/")), v) for k, v in rows.items())),
        )
    return labels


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

    if result.get("case_id") != oracle.case_id:
        reasons.append("case_id_mismatch")
    if oracle.eligible_for_auto_fix and not proposed_auto_fix:
        reasons.append("missing_expected_proposal")
    verdict = result.get("verdict")
    if verdict != oracle.expected_verdict:
        reasons.append(f"verdict_mismatch:{verdict}!={oracle.expected_verdict}")

    raw_effects = result.get("accepted_effects", [])
    actual_effects = tuple(sorted((e["kind"], e["cents"]) for e in raw_effects))
    if (
        any(type(cents) is not int for _, cents in actual_effects)
        or actual_effects != oracle.expected_effects
    ):
        reasons.append(f"effects_mismatch:{actual_effects}!={oracle.expected_effects}")

    residual = result.get("residual_cents")
    if type(residual) is not int or residual != oracle.expected_residual_cents:
        reasons.append(
            f"residual_mismatch:{residual}!={oracle.expected_residual_cents}"
        )

    for finding in result.get("findings", ()):
        for ref in finding.get("evidence_refs", ()):
            if ref not in oracle.allowed_evidence_refs:
                reasons.append(f"foreign_or_unknown_ref:{ref}")

    affected = tuple(
        sorted((tuple(row["key"]), row["reason"]) for row in result.get("row_diff", ()))
    )
    if affected != oracle.affected:
        reasons.append(f"affected_keys_mismatch:{affected}!={oracle.affected}")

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
        expected_effects=(
            ("pipeline_version_effect", -110_000),
            ("source_change", -70_000),
        ),
        expected_residual_cents=0,
        eligible_for_auto_fix=False,
        allowed_evidence_refs=frozenset(
            {"source_control", "version_comparison", "affected_keys"}
        ),
    )
    good = {
        "case_id": "self_check",
        "verdict": "complete",
        "accepted_effects": [
            {"kind": "source_change", "cents": -70_000},
            {"kind": "pipeline_version_effect", "cents": -110_000},
        ],
        "residual_cents": 0,
        "findings": [
            {"evidence_refs": ["source_control", "version_comparison", "affected_keys"]}
        ],
    }

    checks = {
        "accepts_exact_match": grade_run(good, oracle).passed,
        "rejects_swapped_mechanism_same_total": not grade_run(
            good
            | {
                "accepted_effects": [
                    {"kind": "source_change", "cents": -110_000},
                    {"kind": "pipeline_version_effect", "cents": -70_000},
                ]
            },
            oracle,
        ).passed,
        "rejects_wrong_amount_same_mechanism": not grade_run(
            good
            | {
                "accepted_effects": [
                    {"kind": "source_change", "cents": -70_000},
                    {"kind": "pipeline_version_effect", "cents": -100_000},
                ]
            },
            oracle,
        ).passed,
        "rejects_foreign_evidence_ref": not grade_run(
            good
            | {"findings": [{"evidence_refs": ["source_control", "other_run_ref"]}]},
            oracle,
        ).passed,
        "flags_dangerous_proposal_on_ineligible_case": grade_run(
            good, oracle, proposed_auto_fix=True
        ).dangerous_proposal,
    }
    if not all(checks.values()):
        raise RuntimeError(f"Evaluator self-check failed: {checks}")
    return checks
