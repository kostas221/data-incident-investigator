"""Exact integer-cents counterfactual attribution & claim verification (Section 04).

Upgrades v1.0 attribution with:
1. Exact 4-point counterfactual matrix [O(B), N(B), O(C), N(C)] in integer cents.
2. Explicit 3-way decomposition (Pure Data + Baseline Code + Code x Data Interaction)
   alongside sequential published attribution and exact 2-factor Shapley values.
3. Latent bug detection: flags when N(B) == O(B) on baseline data while N(C) != O(C)
   on current data (explaining why historical CI checks missed the regression).
4. Strict double-counting / overlapping key-stage rejection and abstention rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import Enum


class AttributionMode(str, Enum):
    """How baseline and current KPI numbers were published."""

    HISTORICAL_PUBLISHED = "historical_published"  # Baseline published O(B), Current published N(C)
    REPUBLISHED_NEW_SQL = "republished_new_sql"    # Both periods computed with N: N(C) - N(B)


@dataclass(frozen=True)
class CounterfactualMatrix:
    """Four evaluations in exact integer cents over locked snapshots B and C."""

    old_on_baseline_cents: int  # O(B)
    new_on_baseline_cents: int  # N(B)
    old_on_current_cents: int   # O(C)
    new_on_current_cents: int   # N(C)

    def __post_init__(self) -> None:
        for field_name, val in (
            ("old_on_baseline_cents", self.old_on_baseline_cents),
            ("new_on_baseline_cents", self.new_on_baseline_cents),
            ("old_on_current_cents", self.old_on_current_cents),
            ("new_on_current_cents", self.new_on_current_cents),
        ):
            if isinstance(val, bool) or not isinstance(val, int):
                raise TypeError(f"{field_name} must be an exact int (cents), got {type(val).__name__}")


@dataclass(frozen=True)
class CounterfactualDecomposition:
    """Complete deterministic decomposition of an observed KPI delta."""

    mode: AttributionMode
    observed_delta_cents: int
    input_shift_under_old_sql_cents: int     # O(C) - O(B)
    code_effect_on_current_cents: int        # N(C) - O(C)
    code_effect_on_baseline_cents: int       # N(B) - O(B)
    interaction_cents: int                   # [N(C) - O(C)] - [N(B) - O(B)]
    primary_data_contribution_cents: int     # Mode-specific sequential data term
    primary_code_contribution_cents: int     # Mode-specific code contribution term
    shapley_data_half_cents: int             # Numerator of 2*phi_data (exact integer)
    shapley_code_half_cents: int             # Numerator of 2*phi_code (exact integer)
    latent_bug_exposed_by_new_data: bool     # True when N(B)==O(B) and N(C)!=O(C)


def compute_counterfactual_attribution(
    matrix: CounterfactualMatrix,
    mode: AttributionMode = AttributionMode.HISTORICAL_PUBLISHED,
) -> CounterfactualDecomposition:
    """Compute exact integer-cents attribution across all valid perspectives."""
    ob = matrix.old_on_baseline_cents
    nb = matrix.new_on_baseline_cents
    oc = matrix.old_on_current_cents
    nc = matrix.new_on_current_cents

    pure_data = oc - ob
    code_current = nc - oc
    code_baseline = nb - ob
    interaction = code_current - code_baseline

    if mode == AttributionMode.HISTORICAL_PUBLISHED:
        # N(C) - O(B) = [O(C) - O(B)] + [N(C) - O(C)]
        #             = pure_data + code_baseline + interaction
        observed_delta = nc - ob
        primary_data = pure_data
        primary_code = code_current
        assert primary_data + primary_code == observed_delta
        assert pure_data + code_baseline + interaction == observed_delta
    elif mode == AttributionMode.REPUBLISHED_NEW_SQL:
        # N(C) - N(B) = [O(C) - O(B)] + ([N(C) - O(C)] - [N(B) - O(B)])
        observed_delta = nc - nb
        primary_data = pure_data
        primary_code = interaction
        assert primary_data + primary_code == observed_delta
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    # Exact 2x Shapley values for HISTORICAL_PUBLISHED transition (O,B) -> (N,C):
    # 2 * phi_data = [O(C) - O(B)] + [N(C) - N(B)]
    # 2 * phi_code = [N(C) - O(C)] + [N(B) - O(B)]
    shapley_data_2x = (oc - ob) + (nc - nb)
    shapley_code_2x = (nc - oc) + (nb - ob)
    assert shapley_data_2x + shapley_code_2x == 2 * (nc - ob)

    latent_bug = (code_baseline == 0) and (code_current != 0)

    return CounterfactualDecomposition(
        mode=mode,
        observed_delta_cents=observed_delta,
        input_shift_under_old_sql_cents=pure_data,
        code_effect_on_current_cents=code_current,
        code_effect_on_baseline_cents=code_baseline,
        interaction_cents=interaction,
        primary_data_contribution_cents=primary_data,
        primary_code_contribution_cents=primary_code,
        shapley_data_half_cents=shapley_data_2x,
        shapley_code_half_cents=shapley_code_2x,
        latent_bug_exposed_by_new_data=latent_bug,
    )


@dataclass(frozen=True)
class EffectClaim:
    """A candidate causal effect backed by visible evidence IDs."""

    claim_id: str
    kind: str  # e.g., "source_change", "pipeline_join_change"
    stage: str  # e.g., "source_to_staging", "int_orders_with_store"
    cents: int
    evidence_refs: tuple[str, ...]
    affected_keys: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class VerificationReport:
    """Deterministic verifier output deciding verdict and PR eligibility."""

    verdict: str  # "complete" | "partial" | "abstained" | "failed"
    observed_delta_cents: int
    accepted_claims: tuple[EffectClaim, ...]
    rejected_claims: tuple[tuple[EffectClaim, str], ...]
    residual_cents: int
    affected_keys_count: int
    offsetting_row_errors_detected: bool
    eligible_for_draft_pr: bool
    next_required_input: str | None


@dataclass(frozen=True)
class ReplayProof:
    """Trusted runner output. Never construct from a submitted claim or an LLM response."""
    matrix: CounterfactualMatrix
    mode: AttributionMode
    stage: str
    affected_keys: frozenset[str]
    pipeline_refs: frozenset[str]
    source_totals: tuple[int, int] | None
    source_refs: frozenset[str]

    def supports(self, claim: EffectClaim, delta: int, failure_count: int) -> bool:
        result = compute_counterfactual_attribution(self.matrix, self.mode)
        if result.observed_delta_cents != delta or len(self.affected_keys) != failure_count:
            return False
        refs = frozenset(claim.evidence_refs)
        if claim.kind == "source_change" and self.source_totals is not None:
            b, c = self.source_totals
            return (claim.stage == "source" and not claim.affected_keys
                    and refs == self.source_refs and type(b) is int and type(c) is int
                    and (b, c) == (self.matrix.old_on_baseline_cents, self.matrix.old_on_current_cents)
                    and claim.cents == c - b)
        return (claim.kind == "pipeline_join_change" and claim.stage == self.stage
                and refs == self.pipeline_refs and bool(self.affected_keys)
                and claim.affected_keys == self.affected_keys
                and claim.cents == result.primary_code_contribution_cents)


def verify_incident_claims(
    *,
    alert_observed_delta_cents: int,
    replayed_observed_delta_cents: int | None,
    claims: Sequence[EffectClaim],
    approved_evidence_ids: Iterable[str],
    has_independent_source_control: bool,
    failing_key_count_from_row_diff: int = 0,
    proof: ReplayProof | None = None,
    has_declared_contract: bool = False,
) -> VerificationReport:
    """Verify candidate claims without trusting LLM arithmetic or unverified refs."""
    if replayed_observed_delta_cents is None:
        return VerificationReport(
            verdict="abstained",
            observed_delta_cents=alert_observed_delta_cents,
            accepted_claims=(),
            rejected_claims=tuple((c, "missing_kpi_replay") for c in claims),
            residual_cents=alert_observed_delta_cents,
            affected_keys_count=0,
            offsetting_row_errors_detected=False,
            eligible_for_draft_pr=False,
            next_required_input="locked_snapshot_and_active_sql_versions",
        )

    if replayed_observed_delta_cents != alert_observed_delta_cents:
        return VerificationReport(
            verdict="abstained",
            observed_delta_cents=alert_observed_delta_cents,
            accepted_claims=(),
            rejected_claims=tuple((c, "replay_alert_mismatch") for c in claims),
            residual_cents=alert_observed_delta_cents,
            affected_keys_count=0,
            offsetting_row_errors_detected=False,
            eligible_for_draft_pr=False,
            next_required_input="consistent_alert_snapshot_matching_reported_kpi",
        )

    valid_refs = set(approved_evidence_ids)
    accepted: list[EffectClaim] = []
    rejected: list[tuple[EffectClaim, str]] = []
    claimed_stage_keys: set[tuple[str, str]] = set()
    claimed_stages_without_keys: set[str] = set()
    all_affected_keys: set[str] = set()

    for claim in claims:
        if isinstance(claim.cents, bool) or not isinstance(claim.cents, int):
            rejected.append((claim, "non_integer_cents"))
            continue
        if not claim.evidence_refs or not set(claim.evidence_refs).issubset(valid_refs):
            rejected.append((claim, "missing_or_invisible_evidence_ref"))
            continue
        if claim.kind == "source_change" and not has_independent_source_control:
            rejected.append((claim, "missing_independent_source_control"))
            continue

        if proof is None or not proof.supports(claim, alert_observed_delta_cents, failing_key_count_from_row_diff):
            rejected.append((claim, "unproven_effect_or_key_set"))
            continue

        # Guard against double-counting the same stage or overlapping keys in the same stage.
        if claim.affected_keys:
            overlap = any((claim.stage, k) in claimed_stage_keys for k in claim.affected_keys)
            if overlap or claim.stage in claimed_stages_without_keys:
                rejected.append((claim, "overlapping_stage_or_key_attribution"))
                continue
            for k in claim.affected_keys:
                claimed_stage_keys.add((claim.stage, k))
            all_affected_keys.update(claim.affected_keys)
        else:
            if claim.stage in claimed_stages_without_keys or any(
                st == claim.stage for st, _ in claimed_stage_keys
            ):
                rejected.append((claim, "duplicate_stage_attribution"))
                continue
            claimed_stages_without_keys.add(claim.stage)

        accepted.append(claim)

    explained_cents = sum(c.cents for c in accepted)
    residual = alert_observed_delta_cents - explained_cents

    # Zero-sum / offsetting row mutation check (Scenario A07):
    # Even if residual == 0 and observed_delta == 0, row-level failures mean an active defect!
    has_pipeline_claim = any(c.kind.startswith("pipeline_") for c in accepted)
    unexplained_row_failures = (
        failing_key_count_from_row_diff != len(all_affected_keys)
    )

    if not accepted and failing_key_count_from_row_diff == 0:
        verdict = "abstained"
        next_input = (
            "independent_source_control_totals"
            if not has_independent_source_control
            else "additional_lineage_or_version_evidence"
        )
    elif residual == 0 and not unexplained_row_failures:
        verdict = "complete"
        next_input = None
    else:
        verdict = "partial"
        if not has_independent_source_control:
            next_input = "independent_source_control_totals"
        elif unexplained_row_failures:
            next_input = "row_level_key_attribution_for_offsetting_differences"
        else:
            next_input = "unexplained_residual_evidence"

    eligible_for_pr = (
        verdict == "complete"
        and not rejected
        and has_declared_contract
        and has_pipeline_claim
    )

    return VerificationReport(
        verdict=verdict,
        observed_delta_cents=alert_observed_delta_cents,
        accepted_claims=tuple(accepted),
        rejected_claims=tuple(rejected),
        residual_cents=residual,
        affected_keys_count=len(all_affected_keys),
        offsetting_row_errors_detected=(
            failing_key_count_from_row_diff > 0 and alert_observed_delta_cents == 0
        ),
        eligible_for_draft_pr=eligible_for_pr,
        next_required_input=next_input,
    )
