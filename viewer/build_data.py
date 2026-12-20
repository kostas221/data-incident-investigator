"""Build sanitized viewer/data.js from real recorded run artifacts (no API keys, no CoT)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIR = Path(__file__).resolve().parent

RUNS = [
    {
        "id": "case_004_team_recheck",
        "label": "case_004 · Dynamic Team (Live Recheck!)",
        "tag": "live",
        "category": "Success · Genuine Dynamic Recheck",
        "description": "Real model-triggered Round 2 recheck: Orchestrator started with Data worker only (Round 1), saw F1.data join loss, then dynamically dispatched Pipeline worker (triggered_by: [F1.data]) to confirm the deployment caused it.",
        "run_dir": "evals/dev_full_20261219/runs/case_004/team_dynamic/a1",
    },
    {
        "id": "case_004_team_live",
        "label": "case_004 · Dynamic Team (Parallel Round 1)",
        "tag": "live",
        "category": "Success · Multi-Agent Parallel",
        "description": "Two simultaneous causes: pipeline JOIN key change (-EUR 11,000) and real source drop (-EUR 7,000). Both workers ran in parallel in Round 1.",
        "run_dir": "evals/pilot_20261219/runs/case_004/team_dynamic/a1",
    },
    {
        "id": "case_004_single_live",
        "label": "case_004 · Single Agent (Live)",
        "tag": "live",
        "category": "Comparison · Single Agent",
        "description": "Same incident investigated by the single agent with all six tools (cheaper & faster than both team modes).",
        "run_dir": "evals/dev_full_20261219/runs/case_004/single_agent/a1",
    },
    {
        "id": "case_005_team_missing",
        "label": "case_005 · Dynamic Team (Missing Evidence)",
        "tag": "live",
        "category": "Missing Evidence · Abstention",
        "description": "source_control.daily_totals is absent. Pipeline worker proves -EUR 11,000 independently; -EUR 7,000 stays unexplained and the missing table is named.",
        "run_dir": "evals/dev_full_20261219/runs/case_005/team_dynamic/a1",
    },
    {
        "id": "case_001_team_typo_fail",
        "label": "case_001 · Dynamic Team (Failure: ID Typo)",
        "tag": "live",
        "category": "Genuine Failure · Evidence ID Hallucination",
        "description": "Orchestrator got diagnosis right (diagnosis_correct=true), but copied a 17-char evidence_id typo (ev_42102bc1c2c2dee76). The code evaluator rejected the claim.",
        "run_dir": "evals/dev_full_20261219/runs/case_001/team_dynamic/a2",
    },
    {
        "id": "case_007_fixed_empty_fail",
        "label": "case_007 · Fixed Team (Failure: Missed Cause)",
        "tag": "live",
        "category": "Genuine Failure · Synthesis Omission",
        "description": "Fixed team submitted 0 claims and missed the +EUR 5,000 join duplication (diagnosis_correct=false, success=false).",
        "run_dir": "evals/dev_full_20261219/runs/case_007/team_fixed/a1",
    },
]


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def sanitize_evidence(ev_dir: Path) -> dict[str, dict]:
    out = {}
    if not ev_dir.exists():
        return out
    for p in sorted(ev_dir.glob("*.json")):
        ev = load_json(p)
        out[ev["evidence_id"]] = {
            "evidence_id": ev["evidence_id"],
            "kind": ev["kind"],
            "stage": ev["stage"],
            "period": ev["period"],
            "status": ev["status"],
            "missing": ev.get("missing", []),
            "error": ev.get("error"),
            "result": ev.get("result", {}),
        }
    return out


def sanitize_trace(run_path: Path, run_json: dict) -> list[dict]:
    trace_path = run_path / "trace.json"
    if trace_path.exists():
        return load_json(trace_path)
    # Single-agent runs do not write trace.json: build a minimal real tool-call sequence from run.json.
    events = []
    for idx, tc in enumerate(run_json.get("tool_calls", []), 1):
        events.append({
            "seq": idx,
            "round": 1,
            "actor": "single_agent",
            "event": "tool_call",
            "tool": tc.get("tool"),
            "input": tc.get("input"),
            "status": tc.get("status"),
            "evidence_ids": tc.get("evidence_ids", []),
        })
    events.append({
        "seq": len(events) + 1,
        "round": 1,
        "actor": "single_agent",
        "event": run_json.get("stop", "unknown"),
        "claims": len(run_json.get("submitted_claims") or []),
    })
    return events


def sanitize_findings(run_json: dict) -> list[dict]:
    out = []
    for f in run_json.get("findings", []):
        out.append({
            "finding_id": f["finding_id"],
            "worker": f["worker"],
            "round": f["round"],
            "question": f["question"],
            "status": f["status"],
            "finding": f.get("finding"),
            "open_question": f.get("open_question"),
            "evidence_ids": f.get("evidence_ids", []),
            "unknown_evidence_ids": f.get("unknown_evidence_ids", []),
            "tool_calls": f.get("tool_calls", []),
            "turns": f.get("turns"),
        })
    return out


def build() -> None:
    entries = []
    for spec in RUNS:
        run_path = ROOT / spec["run_dir"]
        run_json = load_json(run_path / "run.json")
        case_json = load_json(ROOT / "cases" / run_json["case_id"] / "case.json")
        eval_json = load_json(run_path / "evaluation.json")
        grade_json = load_json(run_path / "grade.json")
        entries.append({
            "id": spec["id"],
            "label": spec["label"],
            "tag": spec["tag"],
            "category": spec["category"],
            "description": spec["description"],
            "run_dir": spec["run_dir"],
            "case_id": run_json["case_id"],
            "architecture": run_json["architecture"],
            "model": run_json.get("llm", {}).get("model"),
            "provider": run_json.get("llm", {}).get("provider"),
            "alert": case_json["alert"],
            "observed_at": case_json["observed_at"],
            "deployments": case_json.get("deployments", []),
            "stop": run_json.get("stop"),
            "rounds": run_json.get("rounds", 1),
            "turns": run_json.get("turns"),
            "usage": run_json.get("usage", {}),
            "notes": run_json.get("notes"),
            "trace": sanitize_trace(run_path, run_json),
            "findings": sanitize_findings(run_json),
            "evidence": sanitize_evidence(run_path / "evidence"),
            "evaluation": {
                "status": eval_json["status"],
                "delta_cents": case_json["alert"]["delta_cents"],
                "explained_cents": eval_json["explained_cents"],
                "unexplained_cents": eval_json["unexplained_cents"],
                "verdicts": [
                    {
                        "accepted": v["accepted"],
                        "reason": v.get("proof") or "; ".join(v.get("reasons") or []),
                        "claim": v["claim"],
                    }
                    for v in eval_json.get("verdicts", [])
                ],
            },
            "grade": grade_json,
        })

    payload = {
        "generated_from": "sanitized recorded runs (no private chain-of-thought, no API keys)",
        "runs": entries,
    }
    js = "window.DII_VIEWER_DATA = " + json.dumps(payload, indent=2, ensure_ascii=False) + ";\n"
    out_file = VIEWER_DIR / "data.js"
    out_file.write_text(js, encoding="utf-8")
    print(f"Wrote {out_file} with {len(entries)} real runs.")


if __name__ == "__main__":
    build()
