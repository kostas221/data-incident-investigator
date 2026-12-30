"""Deterministic investigator: uses the same six tools as the agents, writes claims, no LLM.

It is the reference the agents will be compared against, and it must pass its own evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from time import process_time

from dii.claims import Claim, Report
from dii.evidence import JOINS, Investigation
from dii.tools import Toolbox


@dataclass
class BaselineRun:
    tool_calls: list[dict] = field(default_factory=list)
    cpu_seconds: float = 0.0
    stop: str = "submitted"
    reference_version: int = 1

    def summary(self, budget) -> dict:
        return {"architecture": "baseline", "stop": self.stop, "tool_calls": self.tool_calls,
                "cpu_seconds": self.cpu_seconds, "usage": budget.usage.to_json()}


def run_baseline(inv: Investigation) -> tuple[Report, BaselineRun]:
    run = BaselineRun()
    t0 = process_time()
    report = investigate(inv, tool_calls=run.tool_calls)
    run.cpu_seconds = round(process_time() - t0, 6)
    return report, run


def investigate(inv: Investigation, *, tool_calls: list[dict] | None = None) -> Report:
    tb = Toolbox(inv)

    def call(name, **args):
        result = tb.call(name, args)
        if tool_calls is not None:
            tool_calls.append({"tool": name, "input": args, "status": result["status"],
                               "evidence_ids": result["evidence_ids"]})
        return result

    base, cur = tb.default_periods
    call("compare_metric")
    src = call("check_source_totals")
    src_ids = src["evidence_ids"]
    obs = src["observation"]
    claims: list[Claim] = []

    if src["status"] == "ok":
        control = {p: obs[p]["control_cents"] for p in (base, cur)}
        gap = {p: obs[p]["gap_cents"] for p in (base, cur)}
        if control[cur] != control[base] and (gap[base] == 0 or gap[cur] == 0):
            claims.append(Claim("source_change", "source", control[cur] - control[base], src_ids))
        if gap[cur] != gap[base]:
            claims.append(Claim("load_loss", "loaded", -(gap[cur] - gap[base]), src_ids))
    elif src["status"] == "no_data":
        loaded = {p: obs[p]["loaded_cents"] for p in (base, cur)}
        if loaded[cur] != loaded[base]:
            claims.append(Claim(
                "insufficient_evidence", "loaded", loaded[cur] - loaded[base], src_ids,
                missing_observation=src["missing"][0],
                compatible_explanations=["source_change", "load_loss"],
            ))

    for model in JOINS:  # fan-out needs no deployment: it can come from the data (a dimension row twice)
        joins = call("inspect_join", model=model)
        if joins["status"] == "ok":
            o = joins["observation"]
            dup = o[cur]["duplicated_cents"] - o[base]["duplicated_cents"]
            if dup:
                claims.append(Claim("join_duplication", model, dup, joins["evidence_ids"]))

    for model in inv.deployed_models:
        call("get_lineage_and_runs", model=model)
        diff = call("get_model_diff", model=model)
        versions = call("compare_model_versions", model=model)
        if versions["status"] != "ok":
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
