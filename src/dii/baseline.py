"""Deterministic investigator: uses the same six tools as the agents, writes claims, no LLM.

It is the reference the agents will be compared against, and it must pass its own evaluator.
"""

from __future__ import annotations

from pathlib import Path

from dii.claims import Claim, Report
from dii.evidence import Investigation
from dii.tools import Toolbox


def investigate(inv: Investigation) -> Report:
    tb = Toolbox(inv)
    base, cur = tb.default_periods
    tb.compare_metric()
    src = tb.check_source_totals()
    src_ids = src["evidence_ids"]
    obs = src["observation"]
    claims: list[Claim] = []

    stg = tb.inspect_staging()
    stg_effect = 0
    if stg["status"] == "ok":
        s_obs = stg["observation"]
        stg_effect = s_obs[cur]["effect_cents"] - s_obs[base]["effect_cents"]
        if stg_effect:
            claims.append(Claim("staging_change", "stg_orders", stg_effect, stg["evidence_ids"]))

    if src["status"] == "ok":
        control = {p: obs[p]["control_cents"] for p in (base, cur)}
        gap = {p: obs[p]["gap_cents"] for p in (base, cur)}
        raw_load_gap = -(gap[cur] - gap[base]) - stg_effect
        raw_load_ids: list[str] = []
        raw_load_obs: dict[str, dict] = {}
        if stg_effect and raw_load_gap:
            raw_evs = [inv.raw_load_totals(p) for p in (base, cur)]
            if all(e.status == "ok" for e in raw_evs):
                raw_load_ids = [e.evidence_id for e in raw_evs]
                raw_load_obs = {e.period: e.result for e in raw_evs if e.period is not None}
        if control[cur] != control[base]:
            source_ev_ids = (
                raw_load_ids
                if (raw_load_ids and (raw_load_obs[base]["gap_cents"] == 0 or raw_load_obs[cur]["gap_cents"] == 0))
                else src_ids
            )
            claims.append(Claim("source_change", "source", control[cur] - control[base], source_ev_ids))
        if raw_load_gap:
            if not stg_effect:
                claims.append(Claim("load_loss", "loaded", -(gap[cur] - gap[base]), src_ids))
            elif raw_load_ids:
                actual_raw_gap = -(raw_load_obs[cur]["gap_cents"] - raw_load_obs[base]["gap_cents"])
                if actual_raw_gap:
                    claims.append(Claim("load_loss", "loaded", actual_raw_gap, raw_load_ids))
    elif src["status"] == "no_data":
        loaded = {p: obs[p]["loaded_cents"] for p in (base, cur)}
        if loaded[cur] != loaded[base]:
            claims.append(Claim(
                "insufficient_evidence", "loaded", loaded[cur] - loaded[base], src_ids,
                missing_observation=src["missing"][0],
                compatible_explanations=["source_change", "load_loss"],
            ))

    join_cache: dict[str, dict] = {}
    for model in inv.joins:  # fan-out needs no deployment: it can come from the data (a dimension row twice)
        joins = tb.inspect_join(model)
        join_cache[model] = joins
        if joins["status"] == "ok":
            o = joins["observation"]
            dup = o[cur]["duplicated_cents"] - o[base]["duplicated_cents"]
            if dup:
                claims.append(Claim("join_duplication", model, dup, joins["evidence_ids"]))

    for model in inv.deployed_models:
        if model == "stg_orders" and stg_effect:
            continue
        tb.get_lineage_and_runs(model)
        diff = tb.get_model_diff(model)
        versions = tb.compare_model_versions(model)
        if versions["status"] != "ok":
            joins = join_cache.get(model)
            if joins and joins["status"] == "ok":
                o = joins["observation"]
                dropped = -(o[cur]["dropped_cents"] - o[base]["dropped_cents"])
                if dropped:
                    claims.append(Claim("pipeline_join_change", model, dropped, joins["evidence_ids"]))
            continue
        v = versions["observation"]
        effect = v[cur]["effect_cents"] - v[base]["effect_cents"]
        if not effect:
            continue
        if diff["status"] == "ok" and diff["observation"]["join_only"]:
            claims.append(Claim("pipeline_join_change", model, effect, diff["evidence_ids"] + versions["evidence_ids"]))
        else:
            claims.append(Claim("pipeline_change", model, effect, versions["evidence_ids"]))

    return Report(
        case_id=inv.case["case_id"],
        run_id=inv.run_id,
        snapshot_sha256=inv.snapshot_sha256,
        metric=inv.metric,
        periods={"baseline": base, "current": cur},
        delta_cents=inv.case["alert"]["delta_cents"],
        claims=claims,
    )


def investigate_case(case_dir: Path | str):
    """Convenience: returns (report, evidence, case, snapshot_sha256)."""
    with Investigation(case_dir) as inv:
        report = investigate(inv)
    return report, inv.evidence, inv.case, inv.snapshot_sha256
