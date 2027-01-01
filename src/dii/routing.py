"""Deterministic alert routing generated ONLY from evaluator-accepted claims."""

from __future__ import annotations

from dii.adapters.config import IncidentConfig, default_config
from dii.claims import Evaluation, eur, render


def route_evaluation(ev: Evaluation, alert: dict, config: IncidentConfig | None = None) -> dict:
    """Map accepted claims (never raw LLM prose) to owner tickets for Slack / PagerDuty / Jira."""
    cfg = config or default_config()
    rules = {r.claim_type: r for r in cfg.routing}
    notifications: list[dict] = []
    for v in ev.accepted:
        c = v.claim
        rule = rules.get(c.claim_type)
        owner = rule.owner_team if rule else "data_incidents"
        channel = rule.channel if rule else "#data-incidents"
        severity = rule.severity if rule else "medium"
        notifications.append({
            "owner_team": owner,
            "channel": channel,
            "severity": severity,
            "claim_type": c.claim_type,
            "stage": c.stage,
            "amount_cents": c.amount_cents,
            "amount_display": eur(c.amount_cents) if c.amount_cents is not None else "n/a",
            "evidence_ids": list(c.evidence_ids),
            "missing_observation": c.missing_observation,
            "proof": v.proof,
        })
    if ev.unexplained_cents != 0 and not any(n["claim_type"] == "insufficient_evidence" for n in notifications):
        notifications.append({
            "owner_team": "data_incidents_oncall",
            "channel": "#data-incidents",
            "severity": "high",
            "claim_type": "unexplained_residual",
            "stage": "unexplained",
            "amount_cents": ev.unexplained_cents,
            "amount_display": eur(ev.unexplained_cents),
            "evidence_ids": [],
            "missing_observation": None,
            "proof": None,
        })
    return {
        "case_id": ev.report.case_id,
        "status": ev.status,
        "metric": ev.report.metric,
        "delta_cents": ev.report.delta_cents,
        "explained_cents": ev.explained_cents,
        "unexplained_cents": ev.unexplained_cents,
        "summary_text": render(ev, alert),
        "notifications": notifications,
    }
