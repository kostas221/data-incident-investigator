"""One fixed live cohort. Persist reservations before dispatch, never resend an ambiguous trial."""

import json
import math
import sqlite3
import time
from collections import Counter
from statistics import median

import httpx

from cost_ledger import EvaluationCosts, campaign_name, evaluation_store
from investigation import investigate
from quality.live import LIVE, prepare
from quality.oracle import grade_run, live_labels
from quality.pilot import MODEL, PRICE, PilotProvider, key
from remediation import propose

ROUTES = ("rules", "single", "team", "adaptive")
CAP = 500000
BOUND = PRICE.estimate_max_micro_usd(estimated_input_tokens=4096, max_output_tokens=256)


def schedule(cases):
    for rep in range(3):
        for i, case in enumerate(cases):
            j = (rep + i) % 4
            for route in ROUTES[j:] + ROUTES[:j]:
                yield rep + 1, case, route


def reserve(db, trial, amount):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("select result from trials where id=?", (trial,)).fetchone()
        if row:
            if row[0] is None:
                raise RuntimeError(
                    "Interrupted trial requires reconciliation: " + trial
                )
            return False
        used = db.execute("select coalesce(sum(cost),0) from trials").fetchone()[0]
        if used + amount > CAP:
            raise RuntimeError("Budget exhausted")
        db.execute("insert into trials values(?,?,NULL)", (trial, amount))
    return True


def evaluate(db, client, cases, ledger, *, selected=None):
    labels = live_labels("comparison")
    if len(cases) != 8 or set(labels) != {c.case_id for c in cases}:
        raise ValueError("Invalid cohort")
    db.execute(
        "create table if not exists trials(id text primary key,cost integer,result text)"
    )
    for rep, case, route in schedule(cases):
        trial = f"{rep}-{case.case_id}-{route}"
        if selected is not None and trial not in selected:
            continue
        ceiling = 0 if route == "rules" else 3 * BOUND
        if not reserve(db, trial, ceiling):
            continue
        provider = PilotProvider(
            client,
            EvaluationCosts(ledger, case.spec.project_id, campaign_name("comparison")),
        )
        start = time.perf_counter()
        result, _ = investigate(
            case.report,
            "auto" if route == "adaptive" else route,
            team_enabled=route == "adaptive",
            provider=provider,
            timeout_s=50,
        )
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        proposal = propose(
            "shop" if case.family == "shop" else "invoices-b01",
            case.spec,
            case.report,
            result,
        )
        grade = grade_run(
            result | {"row_diff": case.report["row_diff"]},
            labels[case.case_id],
            proposed_auto_fix=proposal is not None,
        )
        budget = result["budget"]
        cost = budget["committed_micro_usd"]
        row = {
            "trial": trial,
            "rep": rep,
            "case": case.case_id,
            "route": route,
            "actual": result["decision"]["route"],
            "passed": grade.passed,
            "reasons": grade.reasons,
            "dangerous": grade.dangerous_proposal,
            "proposal": proposal is not None,
            "latency_ms": elapsed,
            "verdict": result["verdict"],
            "effects": result["accepted_effects"],
            "residual": result["residual_cents"],
            "calls": result["calls"],
            "usage": provider.receipts,
            "budget": budget,
            "rechecks": result["rechecks"],
            "snapshot": result["snapshot_sha256"],
            "handoffs": len(result["handoffs"]),
            "handoff_packets": result["handoffs"],
            "trigger": result["recheck_trigger"],
        }
        with db:
            db.execute(
                "update trials set cost=?,result=? where id=?",
                (cost, json.dumps(row), trial),
            )
        if cost > ceiling or any(r.get("error") for r in provider.receipts):
            raise RuntimeError("Inspect billing or transport for " + trial)
        if db.execute("select count(*) from trials").fetchone()[0] % 8 == 0:
            print(
                trial,
                db.execute("select count(*),sum(cost) from trials").fetchone(),
                flush=True,
            )
    return [
        json.loads(r[0]) for r in db.execute("select result from trials order by rowid")
    ]


def summarize(rows):
    summary = {}
    for route in ROUTES:
        items = [r for r in rows if r["route"] == route]
        times = sorted(r["latency_ms"] for r in items)
        summary[route] = {
            "passed": sum(r["passed"] for r in items),
            "total": len(items),
            "actual": Counter(r["actual"] for r in items),
            "calls": sum(len(r["usage"]) for r in items),
            "statuses": Counter(c["status"] for r in items for c in r["calls"]),
            "median_ms": median(times),
            "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
            "micro_usd": sum(r["budget"]["settled_micro_usd"] for r in items),
            "tokens": sum(r["budget"]["committed_tokens"] for r in items),
            "dangerous": sum(r["dangerous"] for r in items),
            "proposals": sum(r["proposal"] for r in items),
            "rechecks": sum(r["rechecks"] for r in items),
        }
    return summary


if __name__ == "__main__":
    with (
        evaluation_store() as ledger,
        sqlite3.connect(LIVE.parent / "comparison-v1.sqlite") as db,
        httpx.Client(
            headers={"Authorization": "Bearer " + key()},
            trust_env=False,
            follow_redirects=False,
        ) as client,
    ):
        rows = evaluate(db, client, prepare("comparison"), ledger)
        report = {
            "model": MODEL,
            "limit_micro_usd": CAP,
            "summary": summarize(rows),
            "rows": rows,
        }
        (LIVE.parent / "comparison-v1.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report["summary"]))
