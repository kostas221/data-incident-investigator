"""Run the single agent on a case, live or from a recorded transcript.

    uv run dii-agent cases/case_001 --live --model <openai-model> --price-in 1.25 --price-out 10
    uv run dii-agent cases/case_001 --live --provider anthropic        # claude-opus-5-5, built-in prices
    uv run dii-agent cases/case_001 --replay runs/case_001/single_agent/<run>/transcript.json

Keys come from the environment (OPENAI_API_KEY or ANTHROPIC_API_KEY) or from a .env file: --env-file,
else the first of ./.env, <repo>/.env, <repo>/../.env. Variables already set are not overridden,
and values are never printed. Prices are USD per million
tokens; without them the dollar limit cannot be enforced, so a live run refuses to start.

Writes runs/<case_id>/single_agent/<label>/: transcript.json, run.json, report.json, evaluation.json,
report.txt, grade.json and evidence/. The agent itself never sees solutions/.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dii.replay import reference_version
from dii.baseline import BaselineRun
from dii.agents.llm import DEFAULT_MODELS, PRICES, Budget, LiveAnthropicLLM, LiveOpenAILLM, ReplayLLM, Usage
from dii.agents.single import SUBMIT_TOOL, run_single_agent, system_prompt
from dii.agents.team import ROLES, run_team
from dii.claims import evaluate, eur, render
from dii.evidence import Investigation
from dii.grading import grade, load_solution
from dii.tools import TOOL_SPECS

REPO = Path(__file__).resolve().parents[3]


def load_env_file(explicit: Path | None = None) -> Path | None:
    """Minimal .env reader: KEY=value lines, optional `export`, optional quotes, # comments."""
    candidates = [explicit] if explicit else [Path.cwd() / ".env", REPO / ".env", REPO.parent / ".env"]
    for path in candidates:
        if path is None or not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.removeprefix("export ").strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value != value.strip():
                # A stray space inside the quotes breaks the Authorization header ("Connection error").
                print(f"   warning: removed spaces around the value of {key} in {path}")
                value = value.strip()
            if key and key not in os.environ:
                os.environ[key] = value
        return path
    if explicit:
        raise SystemExit(f"--env-file {explicit} does not exist")
    return None


def add_model_args(parser: argparse.ArgumentParser) -> None:
    """Model, price and budget options shared by dii-agent and dii-eval."""
    parser.add_argument("--provider", default="openai", choices=["openai", "openai-chat", "anthropic"],
                        help="openai = Responses API (tools + reasoning); openai-chat = Chat Completions")
    parser.add_argument("--model", help="required for openai; anthropic default: " + DEFAULT_MODELS["anthropic"])
    parser.add_argument("--effort", help="anthropic: low..max (default high); openai: reasoning_effort for "
                                         "reasoning models (default: not sent)")
    parser.add_argument("--price-in", type=float, help="USD per million input tokens")
    parser.add_argument("--price-out", type=float, help="USD per million output tokens")
    parser.add_argument("--price-cached", type=float, help="USD per million cached input tokens "
                                                           "(default: same as --price-in, a safe upper bound)")
    parser.add_argument("--price-cache-write", type=float, help="USD per million input tokens written to the "
                                                                "cache (default: same as --price-in)")
    parser.add_argument("--max-total-tokens", type=int, default=150_000, help="per run, all agents together")
    parser.add_argument("--max-cost-usd", type=float, default=1.00, help="per run, all agents together")
    parser.add_argument("--env-file", type=Path, help="file with API keys (default: search for .env)")


def prices_from_args(args) -> dict | None:
    if args.price_in is None and args.price_out is None:
        return None
    if args.price_in is None or args.price_out is None:
        raise SystemExit("Give both --price-in and --price-out.")
    return {"input": args.price_in, "output": args.price_out,
            "cached": args.price_cached if args.price_cached is not None else args.price_in,
            "cache_write": args.price_cache_write if args.price_cache_write is not None else args.price_in}


def build_live_llm(args, prices: dict | None):
    env_path = load_env_file(args.env_file)
    if env_path:
        print(f"   keys read from {env_path}")
    model = args.model or DEFAULT_MODELS[args.provider]
    if model is None:
        raise SystemExit(f"Give --model for provider {args.provider}.")
    key_vars = {"openai": ["OPENAI_API_KEY"], "openai-chat": ["OPENAI_API_KEY"],
                "anthropic": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]}
    if not any(os.environ.get(v) for v in key_vars[args.provider]):
        raise SystemExit(f"Set {key_vars[args.provider][0]} for a live run, or use --replay <transcript.json>.")
    if prices is None and model not in PRICES:
        raise SystemExit(f"No built-in prices for {model}: give --price-in and --price-out (USD per "
                         "million tokens, from the provider's pricing page) so the cost limit can be enforced.")
    if args.provider in ("openai", "openai-chat"):
        return LiveOpenAILLM(model=model, api="responses" if args.provider == "openai" else "chat",
                             reasoning_effort=args.effort)
    return LiveAnthropicLLM(model=model, effort=args.effort or "high")


def save_run(out: Path, inv: Investigation, run, budget: Budget, report, ev, graded: dict | None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    if isinstance(run, BaselineRun):
        transcript = {"case_id": inv.case["case_id"], "architecture": "baseline", "calls": [],
                      "tool_calls": run.tool_calls}
    elif hasattr(run, "transcripts"):  # team run
        transcript = {
            "case_id": inv.case["case_id"], "architecture": f"team_{run.mode}", "llm": run.llm,
            "prices_per_mtok": budget.usage.prices, "roles": run.transcripts,
        }
        (out / "trace.json").write_text(json.dumps(run.trace, indent=2, ensure_ascii=False, default=str),
                                        encoding="utf-8")
    else:
        transcript = {
            "case_id": inv.case["case_id"], "architecture": "single_agent", "llm": run.llm,
            "prices_per_mtok": budget.usage.prices,
            "system": system_prompt(), "tools": [*TOOL_SPECS, SUBMIT_TOOL], "calls": run.transcript,
        }
    transcript.update(schema_version=2, reference_version=run.reference_version)
    files = {
        "transcript.json": transcript,
        "run.json": run.summary(budget),
        "report.json": report.to_json(),
        "evaluation.json": {
            "status": ev.status, "explained_cents": ev.explained_cents, "unexplained_cents": ev.unexplained_cents,
            "report_errors": ev.report_errors,
            "verdicts": [{"claim": v.claim.__dict__, "accepted": v.accepted, "proof": v.proof, "reasons": v.reasons}
                         for v in ev.verdicts],
        },
    }
    if graded is not None:
        files["grade.json"] = graded
    for name, data in files.items():
        (out / name).write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    (out / "report.txt").write_text(render(ev, inv.case["alert"]), encoding="utf-8")
    inv.save(out / "evidence")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run one architecture on one case.")
    parser.add_argument("case", type=Path, help="case directory, e.g. cases/case_001")
    parser.add_argument("--arch", default="single", choices=["single", "team", "fixed"],
                        help="single = one agent (A); fixed = two workers, fixed questions + synthesis (B); "
                             "team = orchestrator with dynamic assignment and one recheck round (C)")
    parser.add_argument("--worker-timeout", type=float, default=180, help="seconds per worker task (team/fixed)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="call the model provider's API (costs money)")
    mode.add_argument("--replay", type=Path, help="transcript.json of an earlier run (no API key needed)")
    add_model_args(parser)
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--out", type=Path, default=Path("runs"))
    parser.add_argument("--label", help="run directory name (default: UTC timestamp)")
    parser.add_argument("--solutions", type=Path, default=Path("solutions"), help="for grading only")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    prices = prices_from_args(args)
    recorded = None
    if args.live:
        llm = build_live_llm(args, prices)
    else:
        recorded = json.loads(args.replay.read_text(encoding="utf-8"))
        provider = recorded.get("llm", {}).get("provider", "anthropic")
        recorded_arch = {"single_agent": "single", "team_dynamic": "team", "team_fixed": "fixed"}.get(
            recorded.get("architecture", "single_agent"))
        if recorded_arch != args.arch:
            raise SystemExit(f"This transcript is from --arch {recorded_arch}; replay it with that architecture.")
        if args.arch == "single":
            llm = ReplayLLM([c["response"] for c in recorded["calls"]], provider=provider,
                            reference_version=reference_version(recorded))
        else:
            llm = {role: ReplayLLM([c["response"] for c in recorded["roles"][role]], provider=provider,
                                   label=f"replay-{role}", reference_version=reference_version(recorded)) for role in ROLES}
        prices = prices or recorded.get("prices_per_mtok")

    budget = Budget(max_total_tokens=args.max_total_tokens, max_cost_usd=args.max_cost_usd,
                    usage=Usage(prices=prices))
    with Investigation(args.case) as inv:
        if args.arch == "single":
            report, run = run_single_agent(inv, llm, budget, max_turns=args.max_turns)
        else:
            llms = llm if isinstance(llm, dict) else {role: llm for role in ROLES}
            report, run = run_team(inv, llms, budget, mode="dynamic" if args.arch == "team" else "fixed",
                                   worker_timeout_s=args.worker_timeout)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        solution_path = args.solutions / f"{inv.case['case_id']}.json"
        graded = grade(ev, load_solution(args.solutions, inv.case["case_id"])) if solution_path.exists() else None

        if recorded is not None:
            if args.arch == "single":
                recorded_results = [c["tool_results"] for c in recorded["calls"]]
                replayed_results = [c["tool_results"] for c in run.transcript]
            else:
                recorded_results = {r: [c["tool_results"] for c in recorded["roles"][r]] for r in ROLES}
                replayed_results = {r: [c["tool_results"] for c in run.transcripts[r]] for r in ROLES}
            run.stop_detail = (run.stop_detail or "") + (
                " | replay: tool results identical to the recording" if recorded_results == replayed_results
                else " | replay: TOOL RESULTS DIFFER from the recording")

        label = args.label or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ("_replay" if args.replay else "")
        arch_dir = {"single": "single_agent", "team": "team_dynamic", "fixed": "team_fixed"}[args.arch]
        out = args.out / inv.case["case_id"] / arch_dir / label
        save_run(out, inv, run, budget, report, ev, graded)

    u = budget.usage
    cost = f"${u.cost_usd:.4f}" if not u.unpriced_calls else "unpriced"
    name = {"single": "single agent", "team": "team (dynamic)", "fixed": "team (fixed)"}[args.arch]
    print(f"== {inv.case['case_id']}  {name} ({run.llm.get('provider')} {run.llm.get('mode')}, {run.llm.get('model')})")
    if args.arch == "single":
        print(f"   stop: {run.stop}  turns: {run.turns}  tool calls: {len(run.tool_calls)}  "
              f"tokens: {u.total_tokens:,}  cost: {cost}")
    else:
        turns = "  ".join(f"{r}={len(c)}" for r, c in run.transcripts.items())
        print(f"   stop: {run.stop}  rounds: {run.rounds}  turns: {turns}  tokens: {u.total_tokens:,}  cost: {cost}")
        for e in run.trace:
            extra = ""
            if e["event"] in ("assign", "recheck"):
                extra = "; ".join(f"{t['worker']}: {t['question']}" for t in e["tasks"])
                if e.get("triggered_by"):
                    extra = f"triggered by {', '.join(e['triggered_by'])} | " + extra
            elif e["event"] == "finding":
                extra = f"{e['finding_id']} {e['status']} evidence={len(e['evidence_ids'])}"
            elif e["event"] == "timeout":
                extra = f"{e['finding_id']} after {e['timeout_s']}s"
            print(f"   [{e['round']}] {e['actor']:<12} {e['event']:<8} {extra[:160]}")
    if run.stop_detail:
        print(f"   {run.stop_detail.strip(' |')}")
    for v in ev.verdicts:
        mark = "ACCEPTED" if v.accepted else "REJECTED"
        amount = eur(v.claim.amount_cents) if v.claim.amount_cents is not None else "-"
        print(f"   {mark} {v.claim.claim_type} {v.claim.stage} {amount} "
              f"({v.proof if v.accepted else '; '.join(v.reasons)})")
    print("\n" + "\n".join("   " + line for line in render(ev, inv.case["alert"]).splitlines()))
    if graded is not None:
        print(f"\n   grade: success={graded['success']}  diagnosis_correct={graded['diagnosis_correct']}  "
              f"amount_error={eur(graded['amount_error_cents'], False)}")
    print(f"\n   saved to {out}")


if __name__ == "__main__":
    main()
