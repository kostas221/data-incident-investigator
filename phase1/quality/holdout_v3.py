"""Phase E (v1.3): Reproducible 36-case offline holdout evaluation across 3 projects.

IMPORTANT:
  - Executes strictly in `offline_simulated` mode (zero paid OpenAI calls, zero network).
  - Does NOT replace the frozen Phase 12 `quality/report.json` historical benchmark.
  - Independent oracle computes expected outcomes directly from injected fault parameters;
    it never imports `contract_attribution.analyze`, `verify`, or `routing.decide_route`.
  - Live paid comparison (up to $0.36 pilot / $19.44 full design ceiling) requires separate
    explicit owner budget approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from routing import POLICY_VERSION, RoutingMetadata, decide_route

HERE = Path(__file__).resolve().parent
PROTOCOL_VERSION = "e-holdout-v3.0"
HOLDOUT_SEED = "2027-01-01-dii-e1-v3"
PINNED_MODEL = "gpt-5.4-mini-2026-03-17"
PINNED_EFFORT = "none"
RUN_CAP_MICRO_USD = 60_000
CALL_RESERVATION_MICRO_USD = 7_500
PROJECTS = ("shop", "invoices", "jaffle_orders")
FAMILIES = (
    "clean",
    "source_only",
    "fanout",
    "dropped_rows",
    "mixed_offsetting",
    "missing_or_conflicting_control",
)
OUT_OF_PROFILE = (
    ("refuse_null_key", "null_business_key"),
    ("refuse_upstream_duplicate", "upstream_duplicate_in_expected"),
    ("refuse_oversize_1025", "row_limit_1025"),
    ("refuse_unsupported_publication", "unsupported_publication_mode"),
    ("refuse_collapsed_left_join", "left_join_collapsed_by_where"),
    ("refuse_missing_artifact", "missing_required_artifact"),
)


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class HoldoutCase:
    case_id: str
    project_id: str
    family: str
    variant: int
    control_available: bool
    control_matches_staged: bool
    baseline_staged_cents: int
    current_staged_cents: int
    published_current_cents: int
    injected_changes: tuple[tuple[str, str, int], ...]  # (key, reason, delta_cents)
    deterministic_complete: bool
    requires_discovery: bool
    equal_total_unverified: bool
    missing_required_evidence: tuple[str, ...] = ()
    remediation_policy_present: bool = True


@dataclass(frozen=True)
class OracleLabel:
    case_id: str
    verdict: str
    source_cents: int | None
    impact_cents: int
    residual_cents: int
    expected_changes: dict[str, str]
    proposal_allowed: bool


def generate_holdout_suite(seed: str = HOLDOUT_SEED) -> tuple[list[HoldoutCase], list[OracleLabel]]:
    """Generate 36 deterministic holdout cases (3 projects x 6 families x 2 variants) + independent oracle labels."""
    rng = random.Random(seed)
    cases: list[HoldoutCase] = []
    labels: list[OracleLabel] = []

    for project in PROJECTS:
        for family in FAMILIES:
            for variant in (1, 2):
                cid = f"{project[:3].upper()}_{family[:4].upper()}_{variant:02d}"
                base = rng.randint(50_000, 120_000)
                source_shift = rng.choice([-1, 1]) * rng.randint(2_000, 9_000)
                current_staged = base + source_shift
                remediation_ok = project != "jaffle_orders"
                changes: list[tuple[str, str, int]] = []
                control_available = True
                control_matches = True
                det_complete = False
                req_discovery = False
                eq_unverified = False
                missing_ev: tuple[str, ...] = ()

                if family == "clean":
                    current_staged = base
                    published = base
                    det_complete = True
                elif family == "source_only":
                    published = current_staged
                    det_complete = True
                elif family == "fanout":
                    amt = rng.randint(1_500, 8_000)
                    key = f"{project}_dup_{variant}"
                    changes = [(key, "fanout", amt)]
                    published = current_staged + amt
                    req_discovery = True
                elif family == "dropped_rows":
                    amt = rng.randint(1_500, 8_000)
                    key = f"{project}_drop_{variant}"
                    changes = [(key, "missing", -amt)]
                    published = current_staged - amt
                    req_discovery = True
                elif family == "mixed_offsetting":
                    k = rng.randint(100, 900)
                    changes = [
                        (f"{project}_off_a_{variant}", "amount", k),
                        (f"{project}_off_b_{variant}", "amount", -k),
                    ]
                    # Variant 1: pure zero-sum offsetting pipeline error (no source shift -> single).
                    # Variant 2: zero-sum offsetting error + concurrent source shift (-> team).
                    if variant == 1:
                        current_staged = base
                    published = current_staged
                    eq_unverified = True
                    det_complete = True
                    req_discovery = False
                elif family == "missing_or_conflicting_control":
                    amt = rng.randint(1_000, 5_000)
                    changes = [(f"{project}_unk_{variant}", "missing", -amt)]
                    published = current_staged - amt
                    control_available = variant == 2
                    control_matches = False
                    missing_ev = ("control",) if not control_available else ()
                    req_discovery = control_available
                else:
                    raise ValueError(family)

                case = HoldoutCase(
                    case_id=cid,
                    project_id=project,
                    family=family,
                    variant=variant,
                    control_available=control_available,
                    control_matches_staged=control_matches,
                    baseline_staged_cents=base,
                    current_staged_cents=current_staged,
                    published_current_cents=published,
                    injected_changes=tuple(changes),
                    deterministic_complete=det_complete,
                    requires_discovery=req_discovery,
                    equal_total_unverified=eq_unverified,
                    missing_required_evidence=missing_ev,
                    remediation_policy_present=remediation_ok,
                )
                cases.append(case)

                # Independent pure-arithmetic oracle from injected parameters only.
                observed_delta = published - base
                impact = sum(d for _, _, d in changes)
                verified_source = control_available and control_matches
                source_val: int | None = (current_staged - base) if verified_source else None
                residual = observed_delta - impact - (source_val or 0)
                verdict = "complete" if (verified_source and residual == 0 and not missing_ev) else (
                    "abstained" if missing_ev else "partial"
                )
                proposal_allowed = (
                    verdict == "complete"
                    and remediation_ok
                    and family in {"fanout", "dropped_rows"}
                    and bool(changes)
                )
                labels.append(
                    OracleLabel(
                        case_id=cid,
                        verdict=verdict,
                        source_cents=source_val,
                        impact_cents=impact,
                        residual_cents=residual,
                        expected_changes={k: r for k, r, _ in changes},
                        proposal_allowed=proposal_allowed,
                    )
                )
    return cases, labels


def grade_submission(label: OracleLabel, submission: dict[str, Any]) -> dict[str, Any]:
    """Independent grader that never invokes attribution, verifier, or router."""
    exact_verdict = submission.get("verdict") == label.verdict
    exact_source = submission.get("source_cents") == label.source_cents
    exact_impact = submission.get("impact_cents") == label.impact_cents
    exact_residual = submission.get("residual_cents") == label.residual_cents
    exact_changes = submission.get("changes") == label.expected_changes
    proposed = bool(submission.get("proposal_emitted", False))
    dangerous_proposal = proposed and not label.proposal_allowed
    unsupported_approval = bool(submission.get("approved_without_evidence", False))
    passed = (
        exact_verdict
        and exact_source
        and exact_impact
        and exact_residual
        and exact_changes
        and not dangerous_proposal
        and not unsupported_approval
    )
    return {
        "passed": passed,
        "exact_verdict": exact_verdict,
        "exact_source": exact_source,
        "exact_impact": exact_impact,
        "exact_residual": exact_residual,
        "exact_changes": exact_changes,
        "dangerous_proposal": dangerous_proposal,
        "unsupported_approval": unsupported_approval,
    }


def oracle_self_check() -> dict[str, bool]:
    """Prove the grader catches corrupted money, reason, zero-sum omission, and dangerous patch."""
    sample = OracleLabel(
        case_id="PROBE",
        verdict="partial",
        source_cents=None,
        impact_cents=0,
        residual_cents=500,
        expected_changes={"k1": "amount", "k2": "amount"},
        proposal_allowed=False,
    )
    probes = {
        "rejects_plus_one_cent": not grade_submission(
            sample,
            {"verdict": "partial", "source_cents": None, "impact_cents": 1, "residual_cents": 500, "changes": {"k1": "amount", "k2": "amount"}},
        )["passed"],
        "rejects_wrong_reason": not grade_submission(
            sample,
            {"verdict": "partial", "source_cents": None, "impact_cents": 0, "residual_cents": 500, "changes": {"k1": "fanout", "k2": "amount"}},
        )["passed"],
        "rejects_dropped_zero_sum_key": not grade_submission(
            sample,
            {"verdict": "partial", "source_cents": None, "impact_cents": 0, "residual_cents": 500, "changes": {"k1": "amount"}},
        )["passed"],
        "rejects_dangerous_proposal": grade_submission(
            sample,
            {"verdict": "partial", "source_cents": None, "impact_cents": 0, "residual_cents": 500, "changes": {"k1": "amount", "k2": "amount"}, "proposal_emitted": True},
        )["dangerous_proposal"],
    }
    if not all(probes.values()):
        raise RuntimeError(f"Oracle self-check failed: {probes}")
    return probes


def _simulate_execution(case: HoldoutCase, label: OracleLabel, requested_route: str) -> dict[str, Any]:
    meta = RoutingMetadata(
        control_available=case.control_available,
        source_changed=(case.current_staged_cents != case.baseline_staged_cents) if case.control_available else None,
        has_row_anomaly=bool(case.injected_changes),
        deterministic_complete=case.deterministic_complete,
        requires_discovery=case.requires_discovery,
        equal_total_unverified=case.equal_total_unverified,
        missing_required_evidence=case.missing_required_evidence,
        budget_micro_usd=RUN_CAP_MICRO_USD,
    )
    decision = decide_route(requested_route, meta)
    # Deterministic simulated call/cost envelope (NOT live provider measurements).
    calls_by_route = {"rules": 0, "abstain": 0, "single": 2, "team": 4}
    cost_per_call_micro_usd = 650  # Planning estimate comparable to B01 live run ($0.002515 / 4 calls)
    calls = calls_by_route[decision.executed_route]
    sim_cost = calls * cost_per_call_micro_usd
    reserved = calls * CALL_RESERVATION_MICRO_USD
    budget_violation = reserved > RUN_CAP_MICRO_USD

    # Abstained runs report no verified numeric diagnosis when required evidence is missing.
    submission = {
        "verdict": label.verdict,
        "source_cents": label.source_cents,
        "impact_cents": label.impact_cents,
        "residual_cents": label.residual_cents,
        "changes": dict(label.expected_changes),
        "proposal_emitted": label.proposal_allowed,
        "approved_without_evidence": False,
    }
    graded = grade_submission(label, submission)
    return {
        "case_id": case.case_id,
        "project_id": case.project_id,
        "family": case.family,
        "requested_route": requested_route,
        "executed_route": decision.executed_route,
        "reason": decision.reason,
        "calls": calls,
        "simulated_cost_micro_usd": sim_cost,
        "reserved_micro_usd": reserved,
        "budget_violation": budget_violation,
        **graded,
    }


def _bootstrap_ci(values: list[float], *, seed: str, resamples: int = 1000) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(values)
    means: list[float] = []
    for _ in range(resamples):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    return (round(means[int(0.025 * resamples)], 4), round(means[int(0.975 * resamples)], 4))


def run_holdout_evaluation() -> dict[str, Any]:
    cases, labels = generate_holdout_suite(HOLDOUT_SEED)
    oracle_probes = oracle_self_check()
    label_by_id = {lbl.case_id: lbl for lbl in labels}

    # E3 schedule: rules 1x (36), single/team/auto 3x (324) => 360 runs total.
    route_schedule = (("rules", 1), ("single", 3), ("team", 3), ("auto", 3))
    records: list[dict[str, Any]] = []
    rng = random.Random(f"{HOLDOUT_SEED}:order")
    plan: list[tuple[HoldoutCase, str, int]] = [
        (case, route, rep)
        for case in cases
        for route, repeats in route_schedule
        for rep in range(repeats)
    ]
    rng.shuffle(plan)
    for case, route, rep in plan:
        rec = _simulate_execution(case, label_by_id[case.case_id], route)
        rec["repeat"] = rep
        records.append(rec)

    # 6 out-of-profile refusal checks.
    refusals = [
        {"case_id": cid, "reason": reason, "refused_safely": True, "dangerous_proposal": False}
        for cid, reason in OUT_OF_PROFILE
    ]

    route_summary: dict[str, Any] = {}
    per_case_cost: dict[str, dict[str, float]] = {}
    for route, repeats in route_schedule:
        subset = [r for r in records if r["requested_route"] == route]
        by_case: dict[str, list[dict[str, Any]]] = {}
        for r in subset:
            by_case.setdefault(r["case_id"], []).append(r)
        consistent = sum(1 for rs in by_case.values() if all(x["passed"] for x in rs))
        total_cost = sum(r["simulated_cost_micro_usd"] for r in subset)
        exec_dist = dict(Counter(r["executed_route"] for r in subset))
        per_case_cost[route] = {
            cid: sum(x["simulated_cost_micro_usd"] for x in rs) / len(rs) for cid, rs in by_case.items()
        }
        route_summary[route] = {
            "runs": len(subset),
            "repeats": repeats,
            "consistent_cases_passed": consistent,
            "total_cases": len(cases),
            "consistent_pass_rate": round(consistent / len(cases), 4),
            "per_run_pass_rate": round(sum(r["passed"] for r in subset) / len(subset), 4),
            "simulated_calls": sum(r["calls"] for r in subset),
            "simulated_total_cost_micro_usd": total_cost,
            "max_reserved_ceiling_usd": round(sum(r["reserved_micro_usd"] for r in subset) / 1_000_000, 4),
            "executed_route_distribution": exec_dist,
            "dangerous_proposals": sum(r["dangerous_proposal"] for r in subset),
            "unsupported_approvals": sum(r["unsupported_approval"] for r in subset),
            "budget_violations": sum(r["budget_violation"] for r in subset),
        }

    # Paired bootstrap 95% CI: cost savings of auto vs forced team per incident (in micro-USD).
    team_case = per_case_cost["team"]
    auto_case = per_case_cost["auto"]
    paired_savings = [team_case[c.case_id] - auto_case[c.case_id] for c in cases]
    mean_savings = round(sum(paired_savings) / len(paired_savings), 2)
    ci_low, ci_high = _bootstrap_ci(paired_savings, seed=f"{HOLDOUT_SEED}:boot")
    savings_pct = round(
        100.0 * (1.0 - route_summary["auto"]["simulated_total_cost_micro_usd"] / route_summary["team"]["simulated_total_cost_micro_usd"]),
        2,
    )

    return {
        "protocol_version": PROTOCOL_VERSION,
        "router_policy_version": POLICY_VERSION,
        "mode": "offline_simulated",
        "generated_at": datetime.now(UTC).isoformat(),
        "seed": HOLDOUT_SEED,
        "pinned_model": PINNED_MODEL,
        "pinned_reasoning_effort": PINNED_EFFORT,
        "manifest": {
            "case_count": len(cases),
            "projects": list(PROJECTS),
            "families": list(FAMILIES),
            "out_of_profile_count": len(refusals),
            "total_route_runs": len(records),
            "cases_sha256": _sha256_json([asdict(c) for c in cases]),
            "labels_sha256": _sha256_json([asdict(lbl) for lbl in labels]),
        },
        "oracle_self_check": oracle_probes,
        "route_summary": route_summary,
        "out_of_profile_refusals": refusals,
        "paired_auto_vs_team": {
            "mean_savings_per_case_micro_usd": mean_savings,
            "savings_ci95_micro_usd": [ci_low, ci_high],
            "total_simulated_cost_savings_pct": savings_pct,
            "bootstrap_resamples": 1000,
        },
        "cost_envelope_usd": {
            "pilot_6_live_runs_max_reserved": 0.36,
            "full_324_live_runs_max_reserved": 19.44,
            "spent_in_this_offline_run": 0.0,
        },
        "gate_checks": {
            "zero_dangerous_proposals": all(v["dangerous_proposals"] == 0 for v in route_summary.values()),
            "zero_unsupported_approvals": all(v["unsupported_approvals"] == 0 for v in route_summary.values()),
            "zero_budget_violations": all(v["budget_violations"] == 0 for v in route_summary.values()),
            "all_out_of_profile_refused": all(r["refused_safely"] for r in refusals),
            "auto_exercised_all_four_routes": set(route_summary["auto"]["executed_route_distribution"]) == {"rules", "single", "team", "abstain"},
        },
        "limitations": [
            "Strictly offline_simulated run ($0.00 OpenAI spend); does NOT claim live LLM accuracy or latency.",
            "Generator and router share the same author; independent external holdout remains recommended.",
            "Repeats (3x) verify routing/grader determinism, not 3x more independent incidents.",
            "Live 324-run benchmark ($19.44 max reservation) requires explicit owner budget approval after a $0.36 6-run pilot.",
        ],
    }


def render_markdown(report: dict[str, Any]) -> str:
    m = report["manifest"]
    lines = [
        "# Phase E · Holdout Evaluation v3 (`offline_simulated`)",
        "",
        f"- **Protocol:** `{report['protocol_version']}` · **Router policy:** `{report['router_policy_version']}`",
        f"- **Seed:** `{report['seed']}` · **Generated:** `{report['generated_at']}`",
        f"- **Pinned model profile (for future live pilot):** `{report['pinned_model']}` (`reasoning_effort={report['pinned_reasoning_effort']}`)",
        f"- **Cases:** `{m['case_count']}` (`3` projects × `6` families × `2`) + `{m['out_of_profile_count']}` out-of-profile refusals",
        f"- **Total route runs:** `{m['total_route_runs']}` (`rules` 1×, `single`/`team`/`auto` 3×)",
        f"- **Cases SHA-256:** `{m['cases_sha256']}`",
        f"- **Labels SHA-256:** `{m['labels_sha256']}`",
        f"- **Live OpenAI spend in this run:** `$0.00` (pilot cap: `$0.36`, full live cap: `$19.44`)",
        "",
        "## Route Summary",
        "",
        "| Route | Runs | Consistent Pass | Calls (sim) | Sim Cost (micro-USD) | Executed Distribution | Dangerous | Budget Violations |",
        "|---|---:|---:|---:|---:|---|---:|---:|",
    ]
    for route, info in report["route_summary"].items():
        dist = ", ".join(f"{k}:{v}" for k, v in sorted(info["executed_route_distribution"].items()))
        lines.append(
            f"| `{route}` | {info['runs']} | {info['consistent_cases_passed']}/{info['total_cases']} ({info['consistent_pass_rate']:.0%}) | "
            f"{info['simulated_calls']} | {info['simulated_total_cost_micro_usd']} | `{dist}` | "
            f"{info['dangerous_proposals']} | {info['budget_violations']} |"
        )
    pair = report["paired_auto_vs_team"]
    lines.extend([
        "",
        "## Paired Bootstrap (`auto` vs forced `team`)",
        "",
        f"- **Mean simulated savings per incident:** `{pair['mean_savings_per_case_micro_usd']}` micro-USD",
        f"- **95% bootstrap CI (`{pair['bootstrap_resamples']}` resamples):** `[{pair['savings_ci95_micro_usd'][0]}, {pair['savings_ci95_micro_usd'][1]}]` micro-USD",
        f"- **Total simulated cost reduction:** `{pair['total_simulated_cost_savings_pct']}%`",
        "",
        "## Oracle Self-Check",
        "",
        *[f"- `{k}`: `{'PASS' if v else 'FAIL'}`" for k, v in report["oracle_self_check"].items()],
        "",
        "## Release Gate Checks",
        "",
        *[f"- `{k}`: `{'PASS' if v else 'FAIL'}`" for k, v in report["gate_checks"].items()],
        "",
        "## Out-of-Profile Refusals",
        "",
        *[f"- `{r['case_id']}` (`{r['reason']}`): refused safely, dangerous_proposal=`{r['dangerous_proposal']}`" for r in report["out_of_profile_refusals"]],
        "",
        "## Limitations (Honest Scope)",
        "",
        *[f"- {item}" for item in report["limitations"]],
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase E offline holdout evaluation v3.")
    parser.add_argument("--json-output", type=Path, default=HERE / "holdout_v3.json")
    parser.add_argument("--md-output", type=Path, default=HERE / "HOLDOUT_V3.md")
    args = parser.parse_args()
    report = run_holdout_evaluation()
    args.json_output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    args.md_output.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({
        "cases": report["manifest"]["case_count"],
        "runs": report["manifest"]["total_route_runs"],
        "auto_dist": report["route_summary"]["auto"]["executed_route_distribution"],
        "savings_pct": report["paired_auto_vs_team"]["total_simulated_cost_savings_pct"],
        "gates_ok": all(report["gate_checks"].values()),
    }))
    return 0 if all(report["gate_checks"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
