"""Paid targeted regression only. Never merge with the original benchmark."""

import json
import sqlite3

import httpx

from cost_ledger import evaluation_store
from quality.compare import BOUND, CAP, evaluate
from quality.live import LIVE, prepare
from quality.pilot import key


def run():
    root = LIVE.parent
    baseline = json.loads((root / "comparison-v1.json").read_bytes())["rows"]
    failed = {r["trial"] for r in baseline if not r["passed"]}
    spent = sum(r["budget"]["committed_micro_usd"] for r in baseline)
    if len(baseline) != 96 or len(failed) != 10 or spent + 30 * BOUND > CAP:
        raise ValueError("Unexpected baseline or budget")
    cases = prepare("comparison")
    snapshots = {c.case_id: c.report["input_sha256"]["snapshot"] for c in cases}
    if any(snapshots[r["case"]] != r["snapshot"] for r in baseline):
        raise ValueError("Snapshot drift")
    with (
        evaluation_store() as ledger,
        sqlite3.connect(root / "recheck-v2.sqlite") as db,
        httpx.Client(
            headers={"Authorization": "Bearer " + key()},
            trust_env=False,
            follow_redirects=False,
        ) as client,
    ):
        rows = evaluate(db, client, cases, ledger, selected=failed)
    if {r["trial"] for r in rows} != failed:
        raise ValueError("Incomplete regression")
    (root / "recheck-v2.json").write_text(json.dumps(rows, indent=2))
    print(
        sum(r["passed"] for r in rows),
        sum(r["budget"]["committed_micro_usd"] for r in rows),
    )
    for r in rows:
        print(
            r["trial"],
            r["passed"],
            r["rechecks"],
            r["handoffs"],
            [c["judgment"] for c in r["calls"]],
        )


if __name__ == "__main__":
    run()
