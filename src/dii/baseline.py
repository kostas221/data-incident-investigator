"""Deterministic investigator: runs the two SQL checks, records evidence, writes claims.

No LLM. It is the reference the agents will be compared against, and it must pass its own evaluator.
"""

from __future__ import annotations

from pathlib import Path

from dii.claims import Claim, Report
from dii.evidence import Investigation


def investigate(inv: Investigation) -> Report:
    alert = inv.case["alert"]
    base, cur = alert["baseline_period"], alert["current_period"]
    sa = {p: inv.source_agreement(p) for p in (base, cur)}
    sa_ids = [sa[base].evidence_id, sa[cur].evidence_id]
    claims: list[Claim] = []

    have_control = all(e.status == "ok" and e.result["control_cents"] is not None for e in sa.values())
    loaded = {p: e.result["stages"]["loaded"] for p, e in sa.items()}
    if have_control:
        control = {p: e.result["control_cents"] for p, e in sa.items()}
        if control[cur] != control[base]:
            claims.append(Claim("source_change", "source", control[cur] - control[base], sa_ids))
        gap = {p: control[p] - loaded[p] for p in (base, cur)}
        if gap[cur] != gap[base]:
            claims.append(Claim("load_loss", "loaded", -(gap[cur] - gap[base]), sa_ids))
    elif loaded[cur] != loaded[base]:
        claims.append(Claim(
            "insufficient_evidence", "loaded", loaded[cur] - loaded[base], sa_ids,
            missing_observation="source_control.daily_totals",
            compatible_explanations=["source_change", "load_loss"],
        ))

    for dep in inv.case["deployments"]:
        vc = {p: inv.version_comparison(dep["model"], p) for p in (base, cur)}
        if any(e.status != "ok" for e in vc.values()):
            continue
        effect = vc[cur].result["effect_cents"] - vc[base].result["effect_cents"]
        if effect:
            claim_type = "pipeline_join_change" if vc[cur].result["join_only"] else "pipeline_change"
            claims.append(Claim(claim_type, dep["model"], effect, [vc[base].evidence_id, vc[cur].evidence_id]))

    return Report(
        case_id=inv.case["case_id"],
        run_id=inv.run_id,
        snapshot_sha256=inv.snapshot_sha256,
        metric=inv.metric,
        periods={"baseline": base, "current": cur},
        delta_cents=alert["delta_cents"],
        claims=claims,
    )


def investigate_case(case_dir: Path | str):
    """Convenience: returns (report, evidence, case, snapshot_sha256)."""
    with Investigation(case_dir) as inv:
        report = investigate(inv)
    return report, inv.evidence, inv.case, inv.snapshot_sha256
