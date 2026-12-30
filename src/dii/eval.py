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
import platform
import random
from importlib.metadata import version
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dii.agents import cli as agent_cli
from dii.agents.llm import Budget, ReplayLLM, Usage
from dii.agents.single import SUBMIT_TOOL, run_single_agent, system_prompt
from dii.agents.team import ASSIGN_TOOL, REPORT_FINDING_TOOL, ROLES, orchestrator_system, run_team, worker_system
from dii.baseline import run_baseline
from dii.claims import evaluate, eur
from dii.evidence import Investigation
from dii.grading import DIAGNOSTIC_FLAGS, grade, load_solution
from dii.tools import TOOL_SPECS
from dii.replay import compare_run, reference_version

ROOT = Path(__file__).resolve().parents[2]
SPEC_DIRS = [ROOT / "scenarios" / "specs", ROOT / "scenarios" / "specs_eval"]
FREEZE_FILE = ROOT / "eval" / "freeze-v2.json"
LLM_ARCHS = {"single": "single_agent", "fixed": "team_fixed", "team": "team_dynamic"}
ARCHS = {"baseline": "baseline", **LLM_ARCHS}
FROZEN_FILES = [
    "src/dii/claims.py", "src/dii/evidence.py", "src/dii/tools.py", "src/dii/grading.py", "src/dii/snapshot.py",
    "src/dii/agents/llm.py", "src/dii/agents/single.py", "src/dii/agents/team.py", "docs/metric_definition.md",
    "src/dii/eval.py", "src/dii/baseline.py", "src/dii/builder.py", "src/dii/agents/cli.py",
    "pyproject.toml", "uv.lock", "src/dii/replay.py", "src/dii/agents/evidence_refs.py",
]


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
    dbt_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "dbt_project" / "models").rglob("*")
                       if p.is_file())
    for rel in [*FROZEN_FILES, "dbt_project/dbt_project.yml", "dbt_project/profiles.yml", *dbt_files]:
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
    changed += [f"file:{k}" for k in sorted(frozen["files"].keys() | now["files"].keys())
                if frozen["files"].get(k) != now["files"].get(k)]
    return changed


# -- case selection ------------------------------------------------------------------------------------


def load_specs() -> dict[str, dict]:
    specs = {}
    for split, d in zip(("dev", "eval"), SPEC_DIRS, strict=True):
        for p in sorted(d.glob("*.json")):
            spec = json.loads(p.read_text(encoding="utf-8"))
            case_id = spec.get("case_id")
            family = spec.get("family")
            if not isinstance(case_id, str) or not case_id.strip() or case_id != p.stem:
                raise SystemExit(f"{p}: case_id must match the spec filename")
            if case_id in specs:
                raise SystemExit(f"duplicate case ID: {case_id}")
            if spec.get("split") != split or not isinstance(family, str) or not family.strip():
                raise SystemExit(f"{p}: expected split={split} and a non-empty family")
            specs[case_id] = spec
    return specs


def select_cases(split: str | None, case_ids: list[str] | None) -> list[dict]:
    specs = load_specs()
    if case_ids:
        if len(set(case_ids)) != len(case_ids):
            raise SystemExit("duplicate --case selection")
        missing = [c for c in case_ids if c not in specs]
        if missing:
            raise SystemExit(f"unknown case ids: {missing}")
        chosen = [specs[c] for c in case_ids]
        wrong_split = [c["case_id"] for c in chosen if c["split"] != split]
        if wrong_split:
            raise SystemExit(f"cases outside split={split}: {wrong_split}")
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


def build_plan(specs, archs, attempts, seed):
    rng = random.Random(seed)
    plan = [(spec, "baseline", 1) for spec in specs] if "baseline" in archs else []
    llm_archs = [arch for arch in archs if arch != "baseline"]
    for attempt in range(1, attempts + 1):
        for spec in specs:
            order = llm_archs.copy()
            rng.shuffle(order)
            plan.extend((spec, arch, attempt) for arch in order)
    return plan


def run_keys(plan):
    return [[spec["case_id"], arch, attempt] for spec, arch, attempt in plan]


def dataset_manifest(plan, args, prices):
    """Bind the final run to the reviewed inputs and runtime configuration."""
    files = {}

    def record(key, path):
        with path.open("rb") as stream:
            files[key] = hashlib.file_digest(stream, "sha256").hexdigest()

    for case_id in dict.fromkeys(spec["case_id"] for spec, _, _ in plan):
        record(f"spec:{case_id}", SPEC_DIRS[1] / f"{case_id}.json")
        record(f"solution:{case_id}", args.solutions / f"{case_id}.json")
        case = args.cases_dir / case_id
        for path in sorted(case.rglob("*")):
            if path.is_file():
                record(f"case:{case_id}/{path.relative_to(case).as_posix()}", path)
    variants = ROOT / "scenarios" / "sql_variants"
    for path in sorted(variants.rglob("*.sql")):
        record(f"variant:{path.relative_to(variants).as_posix()}", path)
    return {
        "freeze": current_fingerprint(),
        "files": files,
        "plan": run_keys(plan),
        "config": {k: v for k, v in vars(args).items()
                   if k not in {"cmd", "live", "offline", "prepare", "manifest", "out", "label", "cases_dir", "solutions", "env_file"}},
        "prices": prices,
        "versions": {"python": platform.python_version(),
                     **{pkg: version(pkg) for pkg in ("dbt", "duckdb", "langgraph", "openai", "anthropic")}},
    }


# -- running -------------------------------------------------------------------------------------------


def run_one(case_dir: Path, arch: str, llm_or_llms, budget: Budget, solutions: Path, worker_timeout_s: float):
    t0 = time.perf_counter()
    with Investigation(case_dir) as inv:
        if arch == "baseline":
            report, run = run_baseline(inv)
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
        **{key: graded[key] for key in ("grade_schema_version", *DIAGNOSTIC_FLAGS, "attribution_error_cents")},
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
        "calls": u.calls, "seconds": round(seconds, 6), "cpu_seconds": getattr(run, "cpu_seconds", None),
        "snapshot_sha256": ev.report.snapshot_sha256, "run_dir": str(run_dir),
    }


def _replay_llms(transcript: dict, arch: str):
    if arch == "baseline":
        return None
    provider = transcript.get("llm", {}).get("provider", "anthropic")
    version = reference_version(transcript)
    if arch == "single":
        return ReplayLLM([c["response"] for c in transcript["calls"]], provider=provider, reference_version=version)
    return {r: ReplayLLM([c["response"] for c in transcript["roles"][r]], provider=provider, label=f"replay-{r}",
                         reference_version=version)
            for r in ROLES}


def execute(plan: list[tuple[dict, str, int]], make_llm, out: Path, args, prices: dict | None,
            meta: dict) -> list[dict]:
    rows: list[dict] = []
    spent = 0.0
    try:
        out.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise SystemExit(f"evaluation output already exists: {out}") from None
    meta["started"] = 0
    meta["plan"] = run_keys(plan)
    (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    results_file = out / "results.jsonl"
    results_file.write_text("", encoding="utf-8")
    started_file = out / "started.jsonl"
    started_file.touch()
    for i, (spec, arch, attempt) in enumerate(plan, 1):
        if arch != "baseline" and args.max_eval_cost_usd is not None and spent >= args.max_eval_cost_usd:
            print(f"   eval budget ${args.max_eval_cost_usd:.2f} reached after ${spent:.4f}: "
                  f"{len(plan) - i + 1} runs not started")
            break
        case_dir = args.cases_dir / spec["case_id"]
        budget = Budget(max_total_tokens=args.max_total_tokens, max_cost_usd=args.max_cost_usd, usage=Usage(prices=prices))
        with started_file.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(meta["plan"][i - 1]) + "\n")
        meta["started"] = i
        try:
            llm = None if arch == "baseline" else make_llm(spec, arch, attempt)
            inv, run, report, ev, graded, seconds = run_one(case_dir, arch, llm, budget,
                                                            args.solutions, args.worker_timeout)
            run_dir = out / "runs" / spec["case_id"] / ARCHS[arch] / f"a{attempt}"
            agent_cli.save_run(run_dir, inv, run, budget, report, ev, graded)
            row = result_row(spec, arch, attempt, run, ev, graded, budget, seconds, run_dir.relative_to(out))
        except BaseException:
            write_summary(out, rows, meta)
            raise
        rows.append(row)
        spent += row["cost_usd"]
        with open(results_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        mark = "PASS" if row["success"] else "fail"
        print(f"   [{i:>3}/{len(plan)}] {spec['case_id']} {arch:<6} a{attempt}  {mark}  stop={row['stop']:<16} "
              f"tokens={row['tokens']:>7,}  ${row['cost_usd']:.4f}  {row['seconds']:>5.1f}s")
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


def summarize(rows: list[dict], meta: dict) -> dict:
    archs = [a for a in ARCHS if any(r["arch"] == a for r in rows)]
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
        diagnostics = {}
        for key in DIAGNOSTIC_FLAGS:
            known = [r[key] for r in rs if r.get(key) is not None]
            diagnostics[key] = {"true": sum(known), "measured": len(known)}
        attribution = [r["attribution_error_cents"] for r in rs if r.get("attribution_error_cents") is not None]
        cpu_times = [r["cpu_seconds"] for r in rs if r.get("cpu_seconds") is not None]
        per_arch[a] = {
            "mean_cpu_seconds": round(sum(cpu_times) / len(cpu_times), 6) if cpu_times else None,
            "diagnostics": diagnostics,
            "mean_attribution_error_cents": round(sum(attribution) / len(attribution)) if attribution else None,
            "attribution_measured": len(attribution),
            "runs": n,
            "success": successes,
            "failure_rate": round((n - successes) / n, 4),
            "diagnosis_correct": sum(r["diagnosis_correct"] for r in rs),
            "mean_amount_error_cents": round(sum(r["amount_error_cents"] for r in rs) / n),
            "total_cost_usd": total_cost,
            "mean_cost_usd": round(total_cost / n, 6),
            "cost_per_success_usd": round(total_cost / successes, 6) if successes else None,
            "mean_tokens": round(sum(r["tokens"] for r in rs) / n),
            "mean_tool_calls": round(sum(tool_calls_known) / len(tool_calls_known), 2) if tool_calls_known else None,
            "mean_agent_calls": round(sum(agent_calls_known) / len(agent_calls_known), 2) if agent_calls_known else None,
            "mean_seconds": round(sum(r["seconds"] for r in rs) / n, 1),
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
    for a, b in [("single", "team"), ("single", "fixed"), ("fixed", "team")]:
        if a not in archs or b not in archs:
            continue
        wins = losses = ties = 0
        for c in cases:
            ra = [r["success"] for r in rows if r["case_id"] == c and r["arch"] == a]
            rb = [r["success"] for r in rows if r["case_id"] == c and r["arch"] == b]
            if not ra or not rb:
                continue
            da, db = sum(ra) / len(ra), sum(rb) / len(rb)
            wins += db > da
            losses += db < da
            ties += db == da
        comparisons[f"{b}_vs_{a}"] = {"cases_better": wins, "cases_worse": losses, "cases_tied": ties,
                                      "sign_test_p": round(sign_test(wins, losses), 4)}
    paired = []
    unpaired = []
    if "baseline" in meta.get("archs", archs) and "single" in meta.get("archs", archs):
        for case in sorted(set(meta.get("cases", cases))):
            baseline = [r for r in rows if r["case_id"] == case and r["arch"] == "baseline"]
            single = [r for r in rows if r["case_id"] == case and r["arch"] == "single"]
            snapshots = {r.get("snapshot_sha256") for r in baseline + single}
            if len(baseline) != 1 or len(single) != meta.get("attempts", len(single)) or not single:
                unpaired.append({"case_id": case, "reason": "incomplete attempts"})
            elif len(snapshots) != 1 or None in snapshots:
                unpaired.append({"case_id": case, "reason": "snapshot identity differs or is missing"})
            elif any(r["stop"] == "api_error" for r in single):
                unpaired.append({"case_id": case, "reason": "provider error in single attempts"})
            else:
                passed = sum(r["success"] for r in single)
                outcome = (passed / len(single)) - int(baseline[0]["success"])
                paired.append({"case_id": case, "baseline_success": baseline[0]["success"], "single_passed": passed,
                               "single_attempts": len(single), "single_minus_baseline": outcome})
    failures = [{k: r[k] for k in ("case_id", "arch", "attempt", "stop", "diagnosis_correct", "amount_error_cents",
                                   "run_dir")} for r in rows if not r["success"]]
    progress = None
    if "plan" in meta:
        started = meta.get("started", 0)
        progress = {"planned": len(meta["plan"]), "started": started, "completed": len(rows),
                    "interrupted": started - len(rows), "not_started": len(meta["plan"]) - started}
        if progress["completed"] != progress["planned"]:
            comparisons = {}
    return {"meta": meta, "progress": progress, "per_arch": per_arch, "per_case": per_case, "comparisons": comparisons,
            "baseline_comparison": {"paired": paired, "unpaired": unpaired} if paired or unpaired else None,
            "failures": failures}


def summary_markdown(s: dict) -> str:
    m = s["meta"]
    attempts = "μία εκτέλεση κανόνων" if m.get("archs") == ["baseline"] else m.get("attempts")
    llm = m.get("llm", {})
    runtime = f"`{llm.get('model')}` ({llm.get('provider')}, {m.get('mode')})" if llm else m.get("mode")
    lines = [f"# Αξιολόγηση: {m.get('label')}", "",
             f"- split: `{m.get('split')}` · περιστατικά: {m.get('cases')} · προσπάθειες: {attempts}",
             f"- εκτέλεση · {runtime}",
             f"- όριο ανά run: {m.get('max_total_tokens') or 0:,} tokens, ${m.get('max_cost_usd')} · freeze: {m.get('freeze')}",
             "", "## Ανά αρχιτεκτονική", "",
             "| Αρχιτεκτονική | Επιτυχίες | Σωστή διάγνωση | Μέσο σφάλμα ποσού | Μέσο κόστος | Κόστος / επιτυχία | Συνολικό κόστος | Μέσα tokens | Μέσα tool calls | Μέσος χρόνος | Επανέλεγχοι | Timeouts | Διακοπές |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    if s.get("progress") is not None:
        progress = ", ".join(f"{key}={value}" for key, value in s["progress"].items())
        lines[5:5] = [f"- Κατάσταση εκτέλεσης · {progress}"]
    if "strict_replay" in m:
        check = m["strict_replay"]
        replay_lines = ["- Strict replay · PASS" if check["passed"] else "- Strict replay · FAIL"]
        replay_lines.extend(f"  - {error}" for error in check["errors"])
        lines[5:5] = replay_lines
    for a, p in s["per_arch"].items():
        cps = f"${p['cost_per_success_usd']:.4f}" if p["cost_per_success_usd"] is not None else "n/a"
        mtc = f"{p['mean_tool_calls']:.1f}" if p["mean_tool_calls"] is not None else "n/a"
        lines.append(f"| {a} | {p['success']}/{p['runs']} | {p['diagnosis_correct']}/{p['runs']} | "
                     f"{eur(p['mean_amount_error_cents'], False)} | ${p['mean_cost_usd']:.4f} | {cps} | ${p['total_cost_usd']:.4f} | "
                     f"{p['mean_tokens']:,} | {mtc} | {p['mean_seconds']}s | {p['rechecks']} | {p['timeouts']} | "
                     + ", ".join(f"{k}: {v}" for k, v in p["stops"].items()) + " |")
    if any(p["attribution_measured"] for p in s["per_arch"].values()):
        lines += ["", "## Διαγνωστικές μετρήσεις", "",
                  "| Αρχιτεκτονική | " + " | ".join(DIAGNOSTIC_FLAGS) + " | Μέσο σφάλμα κατανομής |",
                  "|---|" + "---|" * (len(DIAGNOSTIC_FLAGS) + 1)]
        for a, p in s["per_arch"].items():
            counts = [f"{d['true']}/{d['measured']}" if d["measured"] else "n/a"
                      for d in (p["diagnostics"][key] for key in DIAGNOSTIC_FLAGS)]
            amount = p["mean_attribution_error_cents"]
            error = f"{eur(amount, False)} (n={p['attribution_measured']})" if amount is not None else "n/a"
            lines.append(f"| {a} | " + " | ".join([*counts, error]) + " |")
    archs = list(s["per_arch"])
    lines += ["", "## Ανά περιστατικό (επιτυχίες / προσπάθειες)", "", "| Περιστατικό | " + " | ".join(archs) + " |",
              "|---|" + "---|" * len(archs)]
    for c, by in s["per_case"].items():
        lines.append(f"| {c} | " + " | ".join(by.get(a, "-") for a in archs) + " |")
    baseline = s["per_arch"].get("baseline")
    if baseline and baseline["mean_cpu_seconds"] is not None:
        lines += ["", f"Μέσος χρόνος CPU κανόνων · {baseline['mean_cpu_seconds']:.6f} s"]
    if s.get("baseline_comparison"):
        lines += ["", "## Κανόνες και single agent στο ίδιο snapshot", "",
                  "| Περιστατικό | Κανόνες | Single | Διαφορά single |",
                  "|---|---|---|---|"]
        for pair in s["baseline_comparison"]["paired"]:
            lines.append(f"| {pair['case_id']} | {int(pair['baseline_success'])}/1 | "
                         f"{pair['single_passed']}/{pair['single_attempts']} | {pair['single_minus_baseline']:+.1%} |")
        for case in s["baseline_comparison"]["unpaired"]:
            lines.append(f"| {case['case_id']} | — | — | {case['reason']} |")
    if s["comparisons"]:
        lines += ["", "## Σύγκριση ανά περιστατικό (sign test, ισοπαλίες εκτός)", "",
                  "| Σύγκριση | Καλύτερα | Χειρότερα | Ισοπαλίες | p |", "|---|---|---|---|---|"]
        for k, c in s["comparisons"].items():
            lines.append(f"| {k.replace('_vs_', ' έναντι ')} | {c['cases_better']} | {c['cases_worse']} | "
                         f"{c['cases_tied']} | {c['sign_test_p']} |")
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
    run_p.add_argument("--arch", nargs="+", default=list(LLM_ARCHS), choices=list(ARCHS))
    run_p.add_argument("--attempts", type=int, default=3)
    mode = run_p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="call the provider (costs money)")
    mode.add_argument("--offline", action="store_true", help="run the deterministic baseline without a model")
    mode.add_argument("--prepare", action="store_true", help="record the final manifest offline")
    run_p.add_argument("--manifest", type=Path, help="path to the prepared eval manifest")
    run_p.add_argument("--order-seed", type=int, default=20261227)
    agent_cli.add_model_args(run_p)
    run_p.add_argument("--max-eval-cost-usd", type=float, default=2.00,
                       help="stop starting new runs once the whole evaluation has spent this much")
    run_p.add_argument("--worker-timeout", type=float, default=180)

    rep_p = sub.add_parser("replay", help="re-run a recorded evaluation offline and re-score it")
    rep_p.add_argument("eval_dir", type=Path)
    rep_p.add_argument("--worker-timeout", type=float, help="override recorded worker timeout")
    rep_p.add_argument("--strict-replay", action="store_true", help="require matching saved evidence and decisions")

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
    if Path(label).name != label or label in {".", ".."} or ":" in label:
        parser.error("--label must be one directory name")
    out = args.out / label
    if not getattr(args, "prepare", False) and out.exists():
        parser.error(f"evaluation output already exists: {out}")

    strict_errors = []
    if args.cmd == "run":
        diff = freeze_diff()
        freeze_state = "not frozen" if diff is None else ("matches" if not diff else f"CHANGED: {', '.join(diff)}")
        if args.split == "eval" and freeze_state != "matches":
            raise SystemExit(f"Evaluation split refused: freeze {freeze_state}. Run `dii-eval freeze` after the last "
                             "development change, then evaluate without touching prompts, tools or evaluator code.")
        specs = select_cases(args.split, args.case_ids)
        missing = [s["case_id"] for s in specs if not (args.cases_dir / s["case_id"] / "case.json").exists()]
        if missing:
            raise SystemExit(f"cases not built: {missing}. Run `uv run dii-build` first (once; rebuilding changes "
                             "the snapshot and invalidates recorded runs).")
        if args.attempts < 1 or len(set(args.arch)) != len(args.arch):
            parser.error("--attempts must be positive and --arch must not contain duplicates")
        if args.split == "dev" and (args.prepare or args.manifest):
            parser.error("--prepare and --manifest apply only to the eval split")
        needs_llm = any(arch in LLM_ARCHS for arch in args.arch)
        if args.offline and needs_llm:
            parser.error("--offline requires --arch baseline")
        if args.live and not needs_llm:
            parser.error("use --offline with --arch baseline")
        prices = agent_cli.prices_from_args(args) if needs_llm else None
        plan = build_plan(specs, args.arch, args.attempts, args.order_seed)
        if args.split == "eval":
            if args.manifest is None:
                parser.error("--manifest is required for the eval split")
            try:
                manifest = dataset_manifest(plan, args, prices)
                if args.prepare:
                    args.manifest.parent.mkdir(parents=True, exist_ok=True)
                    with args.manifest.open("x", encoding="utf-8") as stream:
                        json.dump(manifest, stream, indent=2)
                    print(f"Prepared eval manifest: {args.manifest}")
                    return
                recorded = json.loads(args.manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                parser.error(f"eval manifest: {exc}")
            if manifest != recorded:
                parser.error("eval manifest differs from the prepared dataset, code or configuration")
        llm = agent_cli.build_live_llm(args, prices) if needs_llm else None
        meta = {"label": label, "mode": "live" if needs_llm else "offline", "split": args.split, "cases": [s["case_id"] for s in specs],
                "archs": args.arch, "attempts": args.attempts, "llm": llm.describe() if llm is not None else {}, "prices_per_mtok": prices,
                "max_total_tokens": args.max_total_tokens, "max_cost_usd": args.max_cost_usd,
                "max_eval_cost_usd": args.max_eval_cost_usd, "worker_timeout_s": args.worker_timeout,
                "freeze": freeze_state, "started_at": datetime.now(timezone.utc).isoformat()}
        meta["order_seed"] = args.order_seed
        if args.split == "eval":
            meta["dataset_manifest"] = manifest
        print(f"== eval {label}: {len(plan)} runs across {len(specs)} cases, freeze {freeze_state}")
        rows = execute(plan, lambda spec, arch, attempt: llm, out, args, prices, meta)
    else:
        src = args.eval_dir
        meta_src = json.loads((src / "meta.json").read_text(encoding="utf-8"))
        old_rows = [json.loads(line) for line in (src / "results.jsonl").read_text(encoding="utf-8").splitlines() if line]
        keys = [(r["case_id"], r["arch"], r["attempt"]) for r in old_rows]
        if len(set(keys)) != len(keys):
            parser.error("recording contains duplicate run keys")
        if args.strict_replay and "plan" in meta_src and set(keys) != {tuple(key) for key in meta_src["plan"]}:
            strict_errors.append("recording does not contain all planned runs")
        if args.strict_replay and not keys:
            strict_errors.append("recording has no completed runs")
        specs = load_specs()
        missing_transcripts = [r["run_dir"] for r in old_rows
                               if not (src / r["run_dir"] / "transcript.json").is_file()]
        if missing_transcripts:
            parser.error(f"recording only partially verifiable; missing transcript in {missing_transcripts[0]}")
        transcripts = {(r["case_id"], r["arch"], r["attempt"]):
                       json.loads((src / r["run_dir"] / "transcript.json").read_text(encoding="utf-8")) for r in old_rows}
        plan = [(specs[r["case_id"]], r["arch"], r["attempt"]) for r in old_rows]
        args.max_total_tokens, args.max_cost_usd = meta_src["max_total_tokens"], meta_src["max_cost_usd"]
        args.max_eval_cost_usd = None
        if args.worker_timeout is None:
            args.worker_timeout = meta_src.get("worker_timeout_s", 180)
        meta = {**meta_src, "label": label, "mode": f"replay of {src.name}", "replayed_at": datetime.now(timezone.utc).isoformat()}
        print(f"== replay of {src.name}: {len(plan)} recorded runs, no API calls")
        rows = execute(plan, lambda spec, arch, attempt: _replay_llms(transcripts[(spec["case_id"], arch, attempt)], arch),
                       out, args, meta_src.get("prices_per_mtok"), meta)
        replayed = {(r["case_id"], r["arch"], r["attempt"]): r for r in rows}
        if args.strict_replay and set(keys) != replayed.keys():
            strict_errors.append("replayed run keys differ from the recording")
        same = 0
        for key, previous in zip(keys, old_rows, strict=True):
            current = replayed.get(key)
            if current is None:
                continue
            if (previous["success"], previous["amount_error_cents"]) == (
                current["success"], current["amount_error_cents"]
            ):
                same += 1
            if args.strict_replay:
                for field in ("success", "diagnosis_correct", "amount_error_cents", "unexplained_cents",
                              "rejected_claims", "stop"):
                    if field in previous and previous[field] != current.get(field):
                        strict_errors.append(f"{key}: different results.jsonl field {field}")
                        break
                try:
                    difference = compare_run(src / previous["run_dir"], out / current["run_dir"])
                except (OSError, ValueError, KeyError) as exc:
                    difference = f"cannot read saved artifacts: {exc}"
                if difference:
                    strict_errors.append(f"{key}: {difference}")
        if args.strict_replay:
            meta["strict_replay"] = {"passed": not strict_errors, "errors": strict_errors}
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
    if strict_errors:
        raise SystemExit(f"Strict replay failed: {strict_errors[0]}")
    if getattr(args, "strict_replay", False):
        print(f"   strict replay passed for {len(rows)} runs")


if __name__ == "__main__":
    main()
