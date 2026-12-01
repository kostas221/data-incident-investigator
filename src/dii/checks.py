"""CLI: run the deterministic investigation on built cases, evaluate its claims, print the report.

    uv run dii-check cases/case_001 cases/case_002 [--save runs]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dii.baseline import investigate_case
from dii.claims import evaluate, eur, render


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Investigate and evaluate built cases.")
    parser.add_argument("cases", nargs="+", type=Path, help="case directories, e.g. cases/case_001")
    parser.add_argument("--save", type=Path, help="write report.json, evaluation.json, evidence/ under DIR/<case_id>")
    args = parser.parse_args(argv)
    # Windows consoles may use a legacy code page (e.g. cp1253); never crash on a character.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    for case_dir in args.cases:
        report, evidence, case, sha = investigate_case(case_dir)
        ev = evaluate(report, evidence, case, sha)
        print(f"\n== {case['case_id']}  (run {report.run_id[:8]}, snapshot {sha[:12]})")

        print("  1) source agreement")
        for e in evidence.values():
            if e.kind == "source_agreement":
                stages = "  ".join(f"{k}={eur(v, False)}" for k, v in e.result["stages"].items())
                control = "n/a" if e.result["control_cents"] is None else eur(e.result["control_cents"], False)
                print(f"     {e.period}: control={control}  {stages}   [{e.evidence_id}]")
        print("  2) same data, before vs after SQL")
        for e in evidence.values():
            if e.kind == "version_comparison":
                r = e.result
                print(f"     {e.stage} @ {e.period}: before={eur(r['before_cents'], False)}  "
                      f"after={eur(r['after_cents'], False)}  effect={eur(r['effect_cents'])}   [{e.evidence_id}]")

        print(f"  evaluation: {ev.status}")
        for v in ev.verdicts:
            mark = "ACCEPTED" if v.accepted else "REJECTED"
            detail = v.proof if v.accepted else "; ".join(v.reasons)
            print(f"     {mark} {v.claim.claim_type} {v.claim.stage} {eur(v.claim.amount_cents)} ({detail})")
        print("\n" + "\n".join("  " + line for line in render(ev, case["alert"]).splitlines()))

        if args.save:
            out = args.save / case["case_id"]
            out.mkdir(parents=True, exist_ok=True)
            (out / "report.json").write_text(json.dumps(report.to_json(), indent=2), encoding="utf-8")
            (out / "evaluation.json").write_text(json.dumps({
                "status": ev.status,
                "explained_cents": ev.explained_cents,
                "unexplained_cents": ev.unexplained_cents,
                "verdicts": [{"claim": v.claim.__dict__, "accepted": v.accepted, "proof": v.proof,
                              "reasons": v.reasons} for v in ev.verdicts],
            }, indent=2, ensure_ascii=False), encoding="utf-8")
            (out / "report.txt").write_text(render(ev, case["alert"]), encoding="utf-8")
            Path(out / "evidence").mkdir(exist_ok=True)
            for e in evidence.values():
                (out / "evidence" / f"{e.evidence_id}.json").write_text(
                    json.dumps(e.to_json(), indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
