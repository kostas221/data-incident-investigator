"""D2/D3: Pre-analysis explainable router for rules, single, team, auto, and abstain.

Operates strictly on cheap metadata (control availability, change indicators, row-anomaly flags,
budget ceiling) — never reads oracle labels or finished row diffs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

POLICY_VERSION = "d2-router-v1"
VALID_REQUESTED_ROUTES = frozenset({"auto", "rules", "single", "team"})
VALID_EXECUTED_ROUTES = frozenset({"rules", "single", "team", "abstain"})


@dataclass(frozen=True)
class RoutingMetadata:
    """Cheap pre-analysis signals safe to inspect before launching any provider call."""

    control_available: bool
    source_changed: bool | None
    has_row_anomaly: bool
    deterministic_complete: bool
    requires_discovery: bool
    missing_required_evidence: tuple[str, ...] = ()
    equal_total_unverified: bool = False
    budget_micro_usd: int = 60_000
    min_single_budget_micro_usd: int = 15_000
    min_team_budget_micro_usd: int = 30_000


@dataclass(frozen=True)
class RoutingDecision:
    requested_route: str
    executed_route: str
    reason: str
    policy_version: str
    evidence_available: tuple[str, ...]
    budget_before: int
    downgraded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_route": self.requested_route,
            "executed_route": self.executed_route,
            "reason": self.reason,
            "policy_version": self.policy_version,
            "evidence_available": list(self.evidence_available),
            "budget_before": self.budget_before,
            "downgraded": self.downgraded,
        }


def decide_route(requested_route: str, meta: RoutingMetadata) -> RoutingDecision:
    """Choose the cheapest safe execution route without silently downgrading explicit requests."""
    if requested_route not in VALID_REQUESTED_ROUTES:
        raise ValueError(f"Unsupported requested_route: {requested_route!r}")

    available: list[str] = ["alert", "snapshot"]
    if meta.control_available:
        available.append("control")
    if meta.deterministic_complete:
        available.append("deterministic_replay")
    if not meta.missing_required_evidence:
        available.append("row_projections")
    avail_tuple = tuple(available)

    # Missing required evidence with no safe collection path always abstains.
    if meta.missing_required_evidence:
        return RoutingDecision(
            requested_route=requested_route,
            executed_route="abstain",
            reason=f"missing_required_evidence:{','.join(meta.missing_required_evidence)}",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )

    # Explicit routes never downgrade silently to a cheaper or different route.
    if requested_route == "rules":
        return RoutingDecision(
            requested_route="rules",
            executed_route="rules",
            reason="explicit_rules",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )
    if requested_route == "single":
        if meta.budget_micro_usd < meta.min_single_budget_micro_usd:
            return RoutingDecision(
                requested_route="single",
                executed_route="abstain",
                reason="insufficient_budget_for_single",
                policy_version=POLICY_VERSION,
                evidence_available=avail_tuple,
                budget_before=meta.budget_micro_usd,
            )
        return RoutingDecision(
            requested_route="single",
            executed_route="single",
            reason="explicit_single",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )
    if requested_route == "team":
        if meta.budget_micro_usd < meta.min_team_budget_micro_usd:
            return RoutingDecision(
                requested_route="team",
                executed_route="abstain",
                reason="insufficient_budget_for_team",
                policy_version=POLICY_VERSION,
                evidence_available=avail_tuple,
                budget_before=meta.budget_micro_usd,
            )
        return RoutingDecision(
            requested_route="team",
            executed_route="team",
            reason="explicit_team",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )

    # Auto routing: zero-sum totals NEVER short-circuit when row anomalies are unverified.
    needs_row_check = meta.has_row_anomaly or meta.equal_total_unverified
    if meta.deterministic_complete and not meta.requires_discovery and not meta.equal_total_unverified:
        return RoutingDecision(
            requested_route="auto",
            executed_route="rules",
            reason="deterministic_complete_zero_provider_calls",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )

    if meta.requires_discovery or (meta.source_changed is True and needs_row_check):
        if meta.budget_micro_usd >= meta.min_team_budget_micro_usd:
            return RoutingDecision(
                requested_route="auto",
                executed_route="team",
                reason="independent_source_and_pipeline_discovery",
                policy_version=POLICY_VERSION,
                evidence_available=avail_tuple,
                budget_before=meta.budget_micro_usd,
            )
        if meta.budget_micro_usd >= meta.min_single_budget_micro_usd:
            return RoutingDecision(
                requested_route="auto",
                executed_route="single",
                reason="budget_limited_to_single",
                policy_version=POLICY_VERSION,
                evidence_available=avail_tuple,
                budget_before=meta.budget_micro_usd,
                downgraded=True,
            )
        return RoutingDecision(
            requested_route="auto",
            executed_route="abstain",
            reason="insufficient_budget_for_discovery",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )

    if needs_row_check or not meta.control_available:
        if meta.budget_micro_usd < meta.min_single_budget_micro_usd:
            return RoutingDecision(
                requested_route="auto",
                executed_route="abstain",
                reason="insufficient_budget_for_single",
                policy_version=POLICY_VERSION,
                evidence_available=avail_tuple,
                budget_before=meta.budget_micro_usd,
            )
        return RoutingDecision(
            requested_route="auto",
            executed_route="single",
            reason="single_open_hypothesis",
            policy_version=POLICY_VERSION,
            evidence_available=avail_tuple,
            budget_before=meta.budget_micro_usd,
        )

    return RoutingDecision(
        requested_route="auto",
        executed_route="rules",
        reason="clean_verified_source_only",
        policy_version=POLICY_VERSION,
        evidence_available=avail_tuple,
        budget_before=meta.budget_micro_usd,
    )
