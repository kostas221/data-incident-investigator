"""Open an evidence record and, optionally, replay it against its snapshot.

    uv run dii-evidence runs/case_001/evidence/ev_6d6382da61a6001d.json
    uv run dii-evidence runs/case_001/evidence/ev_6d6382da61a6001d.json --replay
    uv run dii-evidence ev_6d6382da61a6001d --runs runs --replay

Replay checks, in order: the snapshot file has the recorded sha256, every input file (SQL, artifacts)
has the recorded sha256, and every recorded query returns the recorded rows.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dii.evidence import Evidence, decode_param, safe_resolve, sha256_file, to_jsonable
from dii.snapshot import open_readonly


def find_evidence(ref: str, runs: Path) -> Path:
    p = Path(ref)
    if p.suffix == ".json" and p.exists():
        return p
    hits = sorted(runs.glob(f"*/evidence/{ref}.json"))
    if not hits:
        raise SystemExit(f"evidence {ref} not found under {runs}/*/evidence/ (run dii-check --save {runs})")
    return hits[0]


def replay(ev: Evidence, case_dir: Path) -> list[str]:
    """Returns a list of mismatches; empty means fully reproduced."""
    problems = []
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    snapshot = safe_resolve(case_dir, case["snapshot"])
    if sha256_file(snapshot) != ev.snapshot_sha256:
        return [f"snapshot {snapshot} does not have sha256 {ev.snapshot_sha256}"]
    for inp in ev.inputs:
        actual = sha256_file(safe_resolve(case_dir, inp["path"]))
        if actual != inp["sha256"]:
            problems.append(f"input {inp['path']} changed (sha256 {actual[:12]} != {inp['sha256'][:12]})")
    with open_readonly(snapshot) as con:
        for i, q in enumerate(ev.queries, 1):
            try:
                rows = [to_jsonable(list(r)) for r in
                        con.execute(q["sql"], [decode_param(p) for p in q["params"]]).fetchall()]
            except Exception as exc:
                problems.append(f"query {i} failed: {type(exc).__name__}: {exc}")
                continue
            if rows != q["rows"]:
                problems.append(f"query {i} returned {rows}, recorded {q['rows']}")
    return problems


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Show and replay an evidence record.")
    parser.add_argument("evidence", help="path to ev_*.json, or an evidence_id")
    parser.add_argument("--runs", type=Path, default=Path("runs"), help="where dii-check --save wrote evidence")
    parser.add_argument("--cases", type=Path, default=Path("cases"), help="where the case directories are")
    parser.add_argument("--replay", action="store_true", help="re-run the recorded queries on the snapshot")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    path = find_evidence(args.evidence, args.runs)
    ev = Evidence.from_json(json.loads(path.read_text(encoding="utf-8")))
    case_dir = safe_resolve(args.cases, ev.case_id)

    print(f"evidence   {ev.evidence_id}  ({path})")
    print(f"kind       {ev.kind}   stage {ev.stage}   period {ev.period}   status {ev.status}")
    print(f"case       {ev.case_id}   metric {ev.metric}   run {ev.run_id}")
    print(f"snapshot   {case_dir / 'snapshot.duckdb'}   sha256 {ev.snapshot_sha256}")
    if ev.missing:
        print(f"missing    {', '.join(ev.missing)}")
    if ev.error:
        print(f"error      {ev.error}")
    for inp in ev.inputs:
        print(f"input      {inp['path']}   sha256 {inp['sha256'][:16]}")
    for i, q in enumerate(ev.queries, 1):
        params = ", ".join(f"{p['value']}::{p['type']}" for p in q["params"])
        print(f"\n-- query {i}   params: [{params}]\n{q['sql']}\n-- returned {q['columns']}: {q['rows']}")
    print("\nresult\n" + json.dumps(ev.result, indent=2, ensure_ascii=False))

    if args.replay:
        problems = replay(ev, case_dir)
        if problems:
            print("\nREPLAY: MISMATCH")
            for p in problems:
                print(f"  - {p}")
            raise SystemExit(1)
        print(f"\nREPLAY: reproduced ({len(ev.queries)} queries, {len(ev.inputs)} input files)")


if __name__ == "__main__":
    main()
