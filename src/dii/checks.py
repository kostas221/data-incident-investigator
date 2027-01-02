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


def summarize(e) -> str:
    """One line per evidence record, for humans."""
    head = f"{e.kind:<18} {e.stage:<22} {e.period or '':<10} {e.status:<7}"
    if e.status == "error":
        return f"{head} {e.error}"
    if e.status == "no_data" and not e.result:
        return f"{head} missing: {', '.join(e.missing)}"
    r = e.result
    if e.kind == "stage_totals":
        body = "  ".join(f"{k}={eur(v['cents'], False)}" for k, v in r["stages"].items())
    elif e.kind == "source_totals":
        control = "n/a" if r["control_cents"] is None else eur(r["control_cents"], False)
        body = f"control={control}  loaded={eur(r['loaded_cents'], False)}"
    elif e.kind == "raw_load_totals":
        control = "n/a" if r["control_cents"] is None else eur(r["control_cents"], False)
        body = f"control={control}  raw={eur(r['raw_cents'], False)}  gap={eur(r['gap_cents']) if r['gap_cents'] is not None else 'n/a'}"
    elif e.kind == "staging_reconciliation":
        body = (f"raw={eur(r['raw_cents'], False)}  stg={eur(r['stg_cents'], False)}"
                f"  effect={eur(r['effect_cents'])}")
    elif e.kind == "version_comparison":
        body = (f"before={eur(r['before_cents'], False)}  after={eur(r['after_cents'], False)}"
                f"  effect={eur(r['effect_cents'])}")
    elif e.kind == "join_inspection":
        body = (f"dropped={r['dropped_count']} rows {eur(r['dropped_cents'], False)}"
                f"  duplicated={r['duplicated_rows']} rows {eur(r['duplicated_cents'], False)}"
                f"  kept_by={r['kept_by_key_cents']}")
    elif e.kind == "model_diff":
        body = f"deployed {r['deployed_at']}  join_only={r['join_only']}  changed_lines={len(r['changed_lines'])}"
    elif e.kind == "lineage":
        body = f"parents={[p.split('.')[-1] for p in r['parents']]}  run={r['run']['status'] if r['run'] else None}"
    else:
        body = ""
    if e.missing:
        body += f"  missing: {', '.join(e.missing)}"
    return f"{head} {body}"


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

        print("  evidence")
        for e in evidence.values():
            print(f"     [{e.evidence_id}] {summarize(e)}")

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
