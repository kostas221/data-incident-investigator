"""Run the single agent on a case, live or from a recorded transcript.

    uv run dii-agent cases/case_001 --live --max-cost-usd 0.50      # needs ANTHROPIC_API_KEY
    uv run dii-agent cases/case_001 --replay runs/case_001/single_agent/<run>/transcript.json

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

from dii.agents.llm import DEFAULT_MODEL, Budget, LiveLLM, ReplayLLM
from dii.agents.single import SUBMIT_TOOL, run_single_agent, system_prompt
from dii.claims import evaluate, eur, render
from dii.evidence import Investigation
from dii.grading import grade, load_solution
from dii.tools import TOOL_SPECS


def save_run(out: Path, inv: Investigation, run, budget: Budget, report, ev, graded: dict | None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    transcript = {
        "case_id": inv.case["case_id"], "architecture": "single_agent", "llm": run.llm,
        "system": system_prompt(), "tools": [*TOOL_SPECS, SUBMIT_TOOL], "calls": run.transcript,
    }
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
    parser = argparse.ArgumentParser(description="Run the single agent on one case.")
    parser.add_argument("case", type=Path, help="case directory, e.g. cases/case_001")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="call the Claude API (costs money)")
    mode.add_argument("--replay", type=Path, help="transcript.json of an earlier run (no API key needed)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--max-total-tokens", type=int, default=150_000)
    parser.add_argument("--max-cost-usd", type=float, default=1.00)
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--out", type=Path, default=Path("runs"))
    parser.add_argument("--label", help="run directory name (default: UTC timestamp)")
    parser.add_argument("--solutions", type=Path, default=Path("solutions"), help="for grading only")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    if args.live:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise SystemExit("Set ANTHROPIC_API_KEY for a live run, or use --replay <transcript.json>.")
        llm = LiveLLM(model=args.model, effort=args.effort)
    else:
        recorded = json.loads(args.replay.read_text(encoding="utf-8"))
        llm = ReplayLLM([c["response"] for c in recorded["calls"]])

    budget = Budget(max_total_tokens=args.max_total_tokens, max_cost_usd=args.max_cost_usd)
    with Investigation(args.case) as inv:
        report, run = run_single_agent(inv, llm, budget, max_turns=args.max_turns)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        solution_path = args.solutions / f"{inv.case['case_id']}.json"
        graded = grade(ev, load_solution(args.solutions, inv.case["case_id"])) if solution_path.exists() else None

        if args.replay:
            recorded_results = [c["tool_results"] for c in recorded["calls"]]
            replayed_results = [c["tool_results"] for c in run.transcript]
            run.stop_detail = (run.stop_detail or "") + (
                " | replay: tool results identical to the recording" if recorded_results == replayed_results
                else " | replay: TOOL RESULTS DIFFER from the recording")

        label = args.label or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ("_replay" if args.replay else "")
        out = args.out / inv.case["case_id"] / "single_agent" / label
        save_run(out, inv, run, budget, report, ev, graded)

    u = budget.usage
    print(f"== {inv.case['case_id']}  single agent ({run.llm.get('mode')}, {run.llm.get('model')})")
    print(f"   stop: {run.stop}  turns: {run.turns}  tool calls: {len(run.tool_calls)}  "
          f"tokens: {u.total_tokens:,}  cost: ${u.cost_usd:.4f}")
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
