"""Section 6: compare architectures on the same cases, model, snapshots, information and budget.

    uv run dii-eval run --split dev --live --model gpt-6-luna --price-in 0.10 --price-out 2 --max-eval-cost-usd 2
    uv run dii-eval replay evals/<label>            # re-runs every recorded run offline and re-scores it
    uv run dii-eval freeze                          # records hashes of prompts, tools and code
    uv run dii-eval run --split eval ...            # refused unless the freeze still matches

Each (case, architecture, attempt) starts from clean state: a new Investigation (empty evidence store),
a new budget, a new conversation. Results are compared per case (k/N successes per architecture),
with an exact sign test over cases. Absolute counts are always reported next to rates.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dii import baseline as baseline_mod
from dii.agents import cli as agent_cli
from dii.agents.llm import Budget, ReplayLLM
from dii.agents.single import SUBMIT_TOOL, run_single_agent, system_prompt
from dii.agents.team import ASSIGN_TOOL, REPORT_FINDING_TOOL, ROLES, orchestrator_system, run_team, worker_system
from dii.claims import evaluate, eur
from dii.evidence import Investigation
from dii.grading import grade, load_solution
from dii.tools import TOOL_SPECS

ROOT = Path(__file__).resolve().parents[2]
SPEC_DIRS = [ROOT / "scenarios" / "specs", ROOT / "scenarios" / "specs_eval"]
FREEZE_FILE = ROOT / "eval" / "freeze.json"
ARCHS = {"single": "single_agent", "fixed": "team_fixed", "team": "team_dynamic"}
ALL_ARCHS = {**ARCHS, "baseline": "deterministic_baseline", "hybrid": "hybrid_baseline_single"}
FROZEN_FILES = [
    "src/dii/claims.py", "src/dii/evidence.py", "src/dii/tools.py", "src/dii/grading.py", "src/dii/snapshot.py",
    "src/dii/checks.py", "src/dii/baseline.py", "src/dii/builder.py", "src/dii/eval.py",
    "src/dii/agents/llm.py", "src/dii/agents/single.py", "src/dii/agents/team.py",
    "docs/metric_definition.md", "pyproject.toml", "uv.lock",
]


def git_provenance() -> dict:
    """Best-effort git commit and dirty status for reproducible benchmark metadata."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip())
        return {"commit": commit, "dirty": dirty}
    except Exception:
        return {"commit": None, "dirty": None}


# -- freeze ------------------------------------------------------------------------------------------


def current_fingerprint() -> dict:
    """What must not change between the last look at development results and the final evaluation."""
    def h(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    prompts = {
        "single": system_prompt(), "orchestrator_dynamic": orchestrator_system("dynamic"),
        "orchestrator_fixed": orchestrator_system("fixed"),
        "worker_data": worker_system("data"), "worker_pipeline": worker_system("pipeline"),
    }
    tools = [*TOOL_SPECS, SUBMIT_TOOL, ASSIGN_TOOL, REPORT_FINDING_TOOL]
    files = {}
    for rel in FROZEN_FILES:
        # normalise line endings so a git checkout on another OS does not "unfreeze"
        files[rel] = h((ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n"))
    return {
        "prompts": {k: h(v) for k, v in prompts.items()},
        "tools": h(json.dumps(tools, sort_keys=True)),
        "files": files,
    }


def freeze() -> dict:
    fp = current_fingerprint()
    FREEZE_FILE.parent.mkdir(parents=True, exist_ok=True)
    FREEZE_FILE.write_text(json.dumps({"frozen_at": datetime.now(timezone.utc).isoformat(), **fp}, indent=2),
                           encoding="utf-8")
    return fp


def freeze_diff() -> list[str] | None:
    """None if never frozen; otherwise the list of components that changed since the freeze."""
    if not FREEZE_FILE.exists():
        return None
    frozen = json.loads(FREEZE_FILE.read_text(encoding="utf-8"))
    now = current_fingerprint()
    changed = [f"prompt:{k}" for k in now["prompts"] if frozen["prompts"].get(k) != now["prompts"][k]]
    if frozen["tools"] != now["tools"]:
        changed.append("tools")
    changed += [f"file:{k}" for k in now["files"] if frozen["files"].get(k) != now["files"][k]]
    return changed


# -- case selection ------------------------------------------------------------------------------------


def load_specs() -> dict[str, dict]:
    specs = {}
    for d in SPEC_DIRS:
        for p in sorted(d.glob("*.json")):
            spec = json.loads(p.read_text(encoding="utf-8"))
            specs[spec["case_id"]] = spec
    return specs


def select_cases(split: str | None, case_ids: list[str] | None) -> list[dict]:
    specs = load_specs()
    if case_ids:
        missing = [c for c in case_ids if c not in specs]
        if missing:
            raise SystemExit(f"unknown case ids: {missing}")
        chosen = [specs[c] for c in case_ids]
    else:
        chosen = [s for s in specs.values() if s.get("split", "dev") == split]
    if not chosen:
        raise SystemExit(f"no cases for split={split!r}")
    # A family must not straddle the split: variants of one fault stay on one side.
    sides = defaultdict(set)
    for s in specs.values():
        sides[s.get("family", s["case_id"])].add(s.get("split", "dev"))
    straddling = sorted(f for f, sp in sides.items() if len(sp) > 1)
    if straddling:
        raise SystemExit(f"families on both sides of the dev/eval split: {straddling}")
    return chosen


# -- running -------------------------------------------------------------------------------------------


def run_one(case_dir: Path, arch: str, llm_or_llms, budget: Budget, solutions: Path, worker_timeout_s: float):
    t0 = time.perf_counter()
    with Investigation(case_dir) as inv:
        if arch == "baseline":
            report = baseline_mod.investigate(inv)
            run = type("_BaselineRun", (), {
                "stop": "deterministic", "rounds": 0, "trace": [], "tool_calls": list(inv.evidence),
                "summary": lambda self, b: {"case_id": inv.case["case_id"], "architecture": "deterministic_baseline",
                                            "stop": "deterministic", "usage": b.usage.to_json()},
            })()
        elif arch == "hybrid":
            base_report = baseline_mod.investigate(inv)
            base_ev = evaluate(base_report, inv.evidence, inv.case, inv.snapshot_sha256)
            missing_covered = sum(
                v.claim.amount_cents or 0
                for v in base_ev.accepted
                if v.claim.claim_type == "insufficient_evidence"
            )
            # If baseline already fully explained the alert OR accounted for the entire residual via a
            # proven missing observation (e.g. missing source_control table), no LLM call can improve it.
            baseline_complete = base_ev.status == "fully_explained" or (
                base_ev.unexplained_cents != 0 and missing_covered == base_ev.unexplained_cents
            )
            if baseline_complete:
                report = base_report
                run = type("_HybridBaselineRun", (), {
                    "stop": "deterministic", "branch": "baseline_complete",
                    "rounds": 0, "trace": [], "tool_calls": list(inv.evidence),
                    "summary": lambda self, b: {"case_id": inv.case["case_id"],
                                                "architecture": "hybrid_baseline_single",
                                                "branch": "baseline_complete",
                                                "stop": "deterministic", "usage": b.usage.to_json()},
                })()
            else:
                from dii.checks import summarize as summarize_evidence

                gathered = "\n".join(
                    f"- [{eid}] {summarize_evidence(e)}" for eid, e in inv.evidence.items()
                )
                llm_report, llm_run = run_single_agent(inv, llm_or_llms, budget, initial_context=gathered or None)
                llm_ev = evaluate(llm_report, inv.evidence, inv.case, inv.snapshot_sha256)
                base_keys = {(v.claim.claim_type, v.claim.stage) for v in base_ev.accepted}
                llm_keys = {(v.claim.claim_type, v.claim.stage) for v in llm_ev.accepted}
                llm_rejected = len(llm_ev.verdicts) - len(llm_ev.accepted)
                improves_baseline = (
                    llm_run.stop == "submitted"
                    and llm_ev.status != "rejected_report"
                    and llm_rejected == 0
                    and abs(llm_ev.unexplained_cents) < abs(base_ev.unexplained_cents)
                    and base_keys <= llm_keys
                )
                if improves_baseline:
                    report, run = llm_report, llm_run
                    run.branch = "hybrid_llm"  # type: ignore[attr-defined]
                else:
                    report, run = base_report, llm_run
                    run.branch = "baseline_fallback"  # type: ignore[attr-defined]
        elif arch == "single":
            report, run = run_single_agent(inv, llm_or_llms, budget)
        else:
            llms = llm_or_llms if isinstance(llm_or_llms, dict) else {r: llm_or_llms for r in ROLES}
            report, run = run_team(inv, llms, budget, mode="dynamic" if arch == "team" else "fixed",
                                   worker_timeout_s=worker_timeout_s)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        graded = grade(ev, load_solution(solutions, inv.case["case_id"]))
        seconds = time.perf_counter() - t0
        return inv, run, report, ev, graded, seconds


def result_row(spec: dict, arch: str, attempt: int, run, ev, graded: dict, budget: Budget, seconds: float,
               run_dir: Path) -> dict:
    u = budget.usage
    trace = getattr(run, "trace", [])
    if hasattr(run, "findings"):
        tool_calls = sum(len(f.get("tool_calls", [])) for f in run.findings)
    else:
        tool_calls = len(getattr(run, "tool_calls", []))
    had_timeout = run.stop == "timeout" or any(e.get("event") == "timeout" for e in trace)
    return {
        "case_id": spec["case_id"], "family": spec.get("family"), "arch": arch, "attempt": attempt,
        "success": graded["success"], "diagnosis_correct": graded["diagnosis_correct"],
        "amount_error_cents": graded["amount_error_cents"], "unexplained_cents": ev.unexplained_cents,
        "expected_unexplained_cents": graded["expected_unexplained_cents"],
        "rejected_claims": graded["rejected_claims"], "stop": run.stop,
        "rounds": getattr(run, "rounds", None),
        "recheck": any(e["event"] == "recheck" for e in trace),
        "had_timeout": had_timeout,
        "tool_calls": tool_calls,
        "tokens": u.total_tokens, "cost_usd": round(u.cost_usd, 6), "unpriced_calls": u.unpriced_calls,
        "calls": u.calls, "seconds": round(seconds, 2), "run_dir": str(run_dir),
    }


def _replay_llms(transcript: dict | None, arch: str):
    if transcript is None:
        return None
    provider = transcript.get("llm", {}).get("provider", "anthropic")
    if arch in ("single", "hybrid"):
        return ReplayLLM([c["response"] for c in transcript["calls"]], provider=provider)
    return {r: ReplayLLM([c["response"] for c in transcript["roles"][r]], provider=provider, label=f"replay-{r}")
            for r in ROLES}


def _save_deterministic_run(run_dir: Path, inv: Investigation, run, budget: Budget, report, ev, graded) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "case_id": inv.case["case_id"],
        "architecture": run.summary(budget).get("architecture"),
        "branch": getattr(run, "branch", "deterministic"),
        "stop": getattr(run, "stop", "deterministic"),
        "has_transcript": False,
        "usage": budget.usage.to_json(),
    }
    (run_dir / "run_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "report.json").write_text(json.dumps(report.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "evaluation.json").write_text(
        json.dumps(
            {
                "status": ev.status,
                "explained_cents": ev.explained_cents,
                "unexplained_cents": ev.unexplained_cents,
                "report_errors": ev.report_errors,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if graded is not None:
        (run_dir / "grade.json").write_text(json.dumps(graded, indent=2, ensure_ascii=False), encoding="utf-8")


def execute(plan: list[tuple[dict, str, int]], make_llm, out: Path, args, prices: dict | None,
            meta: dict) -> list[dict]:
    resume = getattr(args, "resume", False)
    rows: list[dict] = []
    done_keys: set[tuple[str, str, int]] = set()
    spent = 0.0
    out.mkdir(parents=True, exist_ok=True)
    results_file = out / "results.jsonl"
    if resume and results_file.exists():
        rows = [json.loads(line) for line in results_file.read_text(encoding="utf-8").splitlines() if line]
        done_keys = {(r["case_id"], r["arch"], r["attempt"]) for r in rows}
        spent = sum(r["cost_usd"] for r in rows)
    else:
        (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        results_file.write_text("", encoding="utf-8")
    for i, (spec, arch, attempt) in enumerate(plan, 1):
        if (spec["case_id"], arch, attempt) in done_keys:
            continue
        if args.max_eval_cost_usd is not None and spent >= args.max_eval_cost_usd:
            print(f"   eval budget ${args.max_eval_cost_usd:.2f} reached after ${spent:.4f}: "
                  f"{len(plan) - i + 1} runs not started")
            break
        case_dir = args.cases_dir / spec["case_id"]
        is_live = bool(getattr(args, "live", False)) and arch != "baseline"
        budget = agent_cli.build_budget(args.max_total_tokens, args.max_cost_usd, prices, live=is_live)
        llm_obj = None if arch == "baseline" else make_llm(spec, arch, attempt)
        inv, run, report, ev, graded, seconds = run_one(case_dir, arch, llm_obj, budget,
                                                        args.solutions, args.worker_timeout)
        run_dir = out / "runs" / spec["case_id"] / ALL_ARCHS[arch] / f"a{attempt}"
        has_transcript = hasattr(run, "transcript") or hasattr(run, "transcripts")
        if has_transcript and getattr(run, "stop", None) != "deterministic":
            agent_cli.save_run(run_dir, inv, run, budget, report, ev, graded)
            (run_dir / "run_meta.json").write_text(
                json.dumps(
                    {
                        "case_id": inv.case["case_id"],
                        "arch": arch,
                        "branch": getattr(run, "branch", arch),
                        "stop": run.stop,
                        "has_transcript": True,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        else:
            _save_deterministic_run(run_dir, inv, run, budget, report, ev, graded)
        row = result_row(spec, arch, attempt, run, ev, graded, budget, seconds, run_dir.relative_to(out))
        rows.append(row)
        spent += row["cost_usd"]
        with open(results_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        mark = "PASS" if row["success"] else "fail"
        print(f"   [{i:>3}/{len(plan)}] {spec['case_id']} {arch:<8} a{attempt}  {mark}  stop={row['stop']:<16} "
              f"tokens={row['tokens']:>7,}  ${row['cost_usd']:.4f}  {row['seconds']:>5.2f}s")
    return rows


# -- summary -------------------------------------------------------------------------------------------


def sign_test(wins: int, losses: int) -> float:
    """Exact two-sided sign test over cases (ties dropped)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def pass_at_k(trials: list[bool], k: int) -> float:
    """Unbiased estimator for probability that at least 1 of k independent attempts succeeds."""
    n, c = len(trials), sum(trials)
    if n < k:
        return float(c > 0)
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def pass_hat_k(trials: list[bool], k: int) -> float:
    """Unbiased estimator for pass^k: probability that ALL k independent attempts succeed."""
    n, c = len(trials), sum(trials)
    if n < k:
        return float(c == n)
    if c < k:
        return 0.0
    return math.comb(c, k) / math.comb(n, k)


def paired_bootstrap_ci(
    by_case_a: dict[str, list[float]],
    by_case_b: dict[str, list[float]],
    resamples: int = 10_000,
    seed: int = 42,
) -> dict:
    """Paired task-level bootstrap 95% CI for mean(B) - mean(A) over shared cases."""
    cases = sorted(set(by_case_a) & set(by_case_b))
    if not cases:
        return {"delta": 0.0, "ci_low": 0.0, "ci_high": 0.0, "significant": False}
    vals_a = {c: sum(by_case_a[c]) / len(by_case_a[c]) for c in cases}
    vals_b = {c: sum(by_case_b[c]) / len(by_case_b[c]) for c in cases}
    observed = (sum(vals_b.values()) - sum(vals_a.values())) / len(cases)
    rng = random.Random(seed)
    diffs = []
    n = len(cases)
    for _ in range(resamples):
        sample = [rng.choice(cases) for _ in range(n)]
        diffs.append((sum(vals_b[c] for c in sample) - sum(vals_a[c] for c in sample)) / n)
    diffs.sort()
    lo = diffs[int(0.025 * resamples)]
    hi = diffs[min(resamples - 1, int(0.975 * resamples))]
    return {
        "delta": round(observed, 4),
        "ci_low": round(lo, 4),
        "ci_high": round(hi, 4),
        "significant": not (lo <= 0 <= hi),
    }


def summarize(rows: list[dict], meta: dict) -> dict:
    archs = [a for a in ALL_ARCHS if any(r["arch"] == a for r in rows)]
    cases = sorted({r["case_id"] for r in rows})
    per_arch = {}
    for a in archs:
        rs = [r for r in rows if r["arch"] == a]
        n = len(rs)
        successes = sum(r["success"] for r in rs)
        total_cost = round(sum(r["cost_usd"] for r in rs), 6)
        rechecks = sum(r["recheck"] for r in rs)
        timeouts = sum(1 for r in rs if r.get("had_timeout") or r.get("stop") == "timeout")
        tool_calls_known = [r["tool_calls"] for r in rs if "tool_calls" in r]
        agent_calls_known = [r["calls"] for r in rs if "calls" in r]
        by_case_trials: dict[str, list[bool]] = defaultdict(list)
        for r in rs:
            by_case_trials[r["case_id"]].append(bool(r["success"]))
        min_attempts = min(len(v) for v in by_case_trials.values())
        k_rel = min(3, min_attempts)
        p_at_k = sum(pass_at_k(v, k_rel) for v in by_case_trials.values()) / len(by_case_trials)
        p_hat_k = sum(pass_hat_k(v, k_rel) for v in by_case_trials.values()) / len(by_case_trials)
        per_arch[a] = {
            "runs": n,
            "success": successes,
            "failure_rate": round((n - successes) / n, 4),
            "pass_at_k": round(p_at_k, 4),
            "pass_hat_k": round(p_hat_k, 4),
            "reliability_k": k_rel,
            "diagnosis_correct": sum(r["diagnosis_correct"] for r in rs),
            "mean_amount_error_cents": round(sum(r["amount_error_cents"] for r in rs) / n),
            "total_cost_usd": total_cost,
            "mean_cost_usd": round(total_cost / n, 6),
            "cost_per_success_usd": round(total_cost / successes, 6) if successes else None,
            "mean_tokens": round(sum(r["tokens"] for r in rs) / n),
            "mean_tool_calls": round(sum(tool_calls_known) / len(tool_calls_known), 2) if tool_calls_known else None,
            "mean_agent_calls": round(sum(agent_calls_known) / len(agent_calls_known), 2) if agent_calls_known else None,
            "mean_seconds": round(sum(r["seconds"] for r in rs) / n, 2),
            "rechecks": rechecks,
            "recheck_rate": round(rechecks / n, 4),
            "timeouts": timeouts,
            "timeout_rate": round(timeouts / n, 4),
            "stops": dict(Counter(r["stop"] for r in rs)),
            "unpriced_runs": sum(1 for r in rs if r["unpriced_calls"]),
        }
    per_case = {c: {a: f"{sum(r['success'] for r in rows if r['case_id'] == c and r['arch'] == a)}/"
                       f"{sum(1 for r in rows if r['case_id'] == c and r['arch'] == a)}"
                    for a in archs} for c in cases}
    comparisons = {}
    pairs = [("baseline", "single"), ("single", "hybrid"), ("single", "team"), ("single", "fixed"), ("fixed", "team")]
    for a, b in pairs:
        if a not in archs or b not in archs:
            continue
        wins = losses = ties = 0
        by_a: dict[str, list[float]] = {}
        by_b: dict[str, list[float]] = {}
        for c in cases:
            ra = [float(r["success"]) for r in rows if r["case_id"] == c and r["arch"] == a]
            rb = [float(r["success"]) for r in rows if r["case_id"] == c and r["arch"] == b]
            if not ra or not rb:
                continue
            by_a[c], by_b[c] = ra, rb
            da, db = sum(ra) / len(ra), sum(rb) / len(rb)
            wins += db > da
            losses += db < da
            ties += db == da
        comparisons[f"{b}_vs_{a}"] = {
            "cases_better": wins,
            "cases_worse": losses,
            "cases_tied": ties,
            "sign_test_p": round(sign_test(wins, losses), 4),
            "bootstrap_95ci": paired_bootstrap_ci(by_a, by_b),
        }
    failures = [{k: r[k] for k in ("case_id", "arch", "attempt", "stop", "diagnosis_correct", "amount_error_cents",
                                   "run_dir")} for r in rows if not r["success"]]
    return {"meta": meta, "per_arch": per_arch, "per_case": per_case, "comparisons": comparisons,
            "failures": failures}


def summary_markdown(s: dict) -> str:
    m = s["meta"]
    lines = [f"# Αξιολόγηση: {m.get('label')}", "",
             f"- split: `{m.get('split')}` · περιστατικά: {m.get('cases')} · προσπάθειες: {m.get('attempts')}",
             f"- μοντέλο: `{m.get('llm', {}).get('model')}` ({m.get('llm', {}).get('provider')}, {m.get('mode')})",
             f"- όριο ανά run: {m.get('max_total_tokens') or 0:,} tokens, ${m.get('max_cost_usd')} · freeze: {m.get('freeze')} · git: `{m.get('git', {}).get('commit')}` (dirty={m.get('git', {}).get('dirty')})",
             "", "## Ανά αρχιτεκτονική", "",
             "| Αρχιτεκτονική | Επιτυχίες | pass^k | Σωστή διάγνωση | Μέσο σφάλμα ποσού | Μέσο κόστος | Κόστος / επιτυχία | Συνολικό κόστος | Μέσα tokens | Μέσα tool calls | Μέσος χρόνος | Επανέλεγχοι | Timeouts | Διακοπές |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for a, p in s["per_arch"].items():
        cps = f"${p['cost_per_success_usd']:.4f}" if p["cost_per_success_usd"] is not None else "n/a"
        mtc = f"{p['mean_tool_calls']:.1f}" if p["mean_tool_calls"] is not None else "n/a"
        lines.append(f"| {a} | {p['success']}/{p['runs']} | {p.get('pass_hat_k', 'n/a')} (k={p.get('reliability_k', '?')}) | {p['diagnosis_correct']}/{p['runs']} | "
                     f"{eur(p['mean_amount_error_cents'], False)} | ${p['mean_cost_usd']:.4f} | {cps} | ${p['total_cost_usd']:.4f} | "
                     f"{p['mean_tokens']:,} | {mtc} | {p['mean_seconds']}s | {p['rechecks']} | {p['timeouts']} | "
                     + ", ".join(f"{k}: {v}" for k, v in p["stops"].items()) + " |")
    archs = list(s["per_arch"])
    lines += ["", "## Ανά περιστατικό (επιτυχίες / προσπάθειες)", "", "| Περιστατικό | " + " | ".join(archs) + " |",
              "|---|" + "---|" * len(archs)]
    for c, by in s["per_case"].items():
        lines.append(f"| {c} | " + " | ".join(by.get(a, "-") for a in archs) + " |")
    if s["comparisons"]:
        lines += ["", "## Σύγκριση ανά περιστατικό (sign test & paired bootstrap 95% CI)", "",
                  "| Σύγκριση | Καλύτερα | Χειρότερα | Ισοπαλίες | p | Δ(success) 95% CI |", "|---|---|---|---|---|---|"]
        for k, c in s["comparisons"].items():
            ci = c.get("bootstrap_95ci") or {}
            ci_str = f"{ci.get('delta', 0):+.4f} [{ci.get('ci_low', 0):+.4f}, {ci.get('ci_high', 0):+.4f}]"
            lines.append(f"| {k.replace('_vs_', ' έναντι ')} | {c['cases_better']} | {c['cases_worse']} | "
                         f"{c['cases_tied']} | {c['sign_test_p']} | {ci_str} |")
    if s["failures"]:
        lines += ["", "## Αποτυχίες", "", "| Περιστατικό | Αρχιτεκτονική | Προσπάθεια | Διακοπή | Διάγνωση | Σφάλμα ποσού | Run |",
                  "|---|---|---|---|---|---|---|"]
        for f in s["failures"]:
            lines.append(f"| {f['case_id']} | {f['arch']} | {f['attempt']} | {f['stop']} | "
                         f"{'σωστή' if f['diagnosis_correct'] else 'λάθος'} | {eur(f['amount_error_cents'], False)} | "
                         f"`{f['run_dir']}` |")
    return "\n".join(lines) + "\n"


def write_summary(out: Path, rows: list[dict], meta: dict) -> dict:
    s = summarize(rows, meta)
    (out / "summary.json").write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "summary.md").write_text(summary_markdown(s), encoding="utf-8")
    return s


# -- CLI -------------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate architectures on many cases.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="run architectures x cases x attempts")
    run_p.add_argument("--split", default="dev", choices=["dev", "eval"])
    run_p.add_argument("--case", dest="case_ids", action="append", help="only these case ids (repeatable)")
    run_p.add_argument("--arch", nargs="+", default=list(ARCHS), choices=list(ALL_ARCHS))
    run_p.add_argument("--attempts", type=int, default=3)
    run_p.add_argument("--live", action="store_true", help="call the provider (costs money; omit for baseline-only)")
    agent_cli.add_model_args(run_p)
    run_p.add_argument("--max-eval-cost-usd", type=float, default=2.00,
                       help="stop starting new runs once the whole evaluation has spent this much")
    run_p.add_argument("--worker-timeout", type=float, default=180)
    run_p.add_argument("--allow-unfrozen", action="store_true", help="eval split only: run although the freeze changed")
    run_p.add_argument("--resume", action="store_true", help="append missing runs to an existing eval directory")

    rep_p = sub.add_parser("replay", help="re-run a recorded evaluation offline and re-score it")
    rep_p.add_argument("eval_dir", type=Path)
    rep_p.add_argument("--worker-timeout", type=float, default=180)

    sub.add_parser("freeze", help="record hashes of prompts, tools and evaluator code")

    for p in (run_p, rep_p):
        p.add_argument("--cases-dir", type=Path, default=ROOT / "cases")
        p.add_argument("--solutions", type=Path, default=ROOT / "solutions")
        p.add_argument("--out", type=Path, default=ROOT / "evals")
        p.add_argument("--label", help="output directory name (default: UTC timestamp)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    if args.cmd == "freeze":
        fp = freeze()
        print(f"frozen: {len(fp['prompts'])} prompts, tools, {len(fp['files'])} files -> {FREEZE_FILE}")
        return

    label = args.label or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out / label

    if args.cmd == "run":
        diff = freeze_diff()
        freeze_state = "not frozen" if diff is None else ("matches" if not diff else f"CHANGED: {', '.join(diff)}")
        if args.split == "eval" and freeze_state != "matches" and not args.allow_unfrozen:
            raise SystemExit(f"Evaluation split refused: freeze {freeze_state}. Run `dii-eval freeze` after the last "
                             "development change, then evaluate without touching prompts, tools or evaluator code.")
        specs = select_cases(args.split, args.case_ids)
        missing = [s["case_id"] for s in specs if not (args.cases_dir / s["case_id"] / "case.json").exists()]
        if missing:
            raise SystemExit(f"cases not built: {missing}. Run `uv run dii-build` first (once; rebuilding changes "
                             "the snapshot and invalidates recorded runs).")
        needs_llm = any(a != "baseline" for a in args.arch)
        if needs_llm and not args.live:
            raise SystemExit("Pass --live for LLM architectures (single/fixed/team/hybrid), or --arch baseline.")
        prices = agent_cli.prices_from_args(args) if needs_llm else None
        llm = agent_cli.build_live_llm(args, prices) if needs_llm else None
        plan = [(s, a, k) for s in specs for a in args.arch for k in range(1, args.attempts + 1)]
        llm_desc = llm.describe() if llm is not None else {"provider": "none", "mode": "deterministic", "model": "baseline"}
        meta = {"label": label, "mode": "live" if needs_llm else "offline-baseline", "split": args.split,
                "cases": [s["case_id"] for s in specs],
                "archs": args.arch, "attempts": args.attempts, "llm": llm_desc, "prices_per_mtok": prices,
                "max_total_tokens": args.max_total_tokens, "max_cost_usd": args.max_cost_usd,
                "max_eval_cost_usd": args.max_eval_cost_usd, "worker_timeout_s": args.worker_timeout,
                "freeze": freeze_state, "git": git_provenance(), "started_at": datetime.now(timezone.utc).isoformat()}
        print(f"== eval {label}: {len(plan)} runs ({len(specs)} cases x {len(args.arch)} archs x {args.attempts}), "
              f"freeze {freeze_state}")
        rows = execute(plan, lambda spec, arch, attempt: llm, out, args, prices, meta)
    else:
        src = args.eval_dir
        meta_src = json.loads((src / "meta.json").read_text(encoding="utf-8"))
        old_rows = [json.loads(line) for line in (src / "results.jsonl").read_text(encoding="utf-8").splitlines() if line]
        specs = load_specs()
        transcripts: dict[tuple[str, str, int], dict | None] = {}
        for r in old_rows:
            key = (r["case_id"], r["arch"], r["attempt"])
            t_path = src / r["run_dir"] / "transcript.json"
            if t_path.exists():
                transcripts[key] = json.loads(t_path.read_text(encoding="utf-8"))
            elif r["arch"] in ("baseline", "hybrid") or r.get("stop") == "deterministic":
                transcripts[key] = None
            else:
                raise FileNotFoundError(f"Missing transcript for recorded run {key}: {t_path}")
        plan = [(specs[r["case_id"]], r["arch"], r["attempt"]) for r in old_rows]
        args.max_total_tokens, args.max_cost_usd = meta_src["max_total_tokens"], meta_src["max_cost_usd"]
        args.max_eval_cost_usd = None
        meta = {**meta_src, "label": label, "mode": f"replay of {src.name}", "replayed_at": datetime.now(timezone.utc).isoformat()}
        print(f"== replay of {src.name}: {len(plan)} recorded runs, no API calls")
        rows = execute(plan, lambda spec, arch, attempt: _replay_llms(transcripts[(spec["case_id"], arch, attempt)], arch),
                       out, args, meta_src.get("prices_per_mtok"), meta)
        same = sum(1 for a, b in zip(old_rows, rows, strict=True) if (a["success"], a["amount_error_cents"]) == (b["success"], b["amount_error_cents"]))
        print(f"   reproduced {same}/{len(old_rows)} recorded outcomes")
        meta["reproduced"] = f"{same}/{len(old_rows)}"

    s = write_summary(out, rows, meta)
    print()
    for a, p in s["per_arch"].items():
        print(f"   {a:<7} success {p['success']}/{p['runs']}  diagnosis {p['diagnosis_correct']}/{p['runs']}  "
              f"mean ${p['mean_cost_usd']:.4f}  total ${p['total_cost_usd']:.4f}  mean {p['mean_tokens']:,} tokens  "
              f"{p['mean_seconds']}s  rechecks {p['rechecks']}")
    for k, c in s["comparisons"].items():
        print(f"   {k}: better on {c['cases_better']} cases, worse on {c['cases_worse']}, tied {c['cases_tied']} "
              f"(sign test p={c['sign_test_p']})")
    print(f"\n   summary: {out / 'summary.md'}")


if __name__ == "__main__":
    main()
