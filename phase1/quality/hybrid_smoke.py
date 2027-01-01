"""One explicit paid integration check with no remediation or publication."""

import json
import sqlite3

import httpx

from cost_ledger import EvaluationCosts, campaign_name, evaluation_store
from hybrid import diagnose
from provider_profile import MODEL
from quality.compare import reserve
from quality.explore import verified_input
from quality.model_eval import API, ROOT
from quality.pilot import key


def run():
    item = verified_input("I202")
    trial = "I202-hybrid-v2"
    output = ROOT / "hybrid-smoke-v2.json"
    with (
        evaluation_store() as ledger,
        sqlite3.connect(ROOT / "hybrid-smoke.sqlite") as db,
        httpx.Client(
            headers={"Authorization": "Bearer " + key()}, trust_env=False
        ) as client,
    ):
        api = API(
            client,
            MODEL,
            EvaluationCosts(ledger, item[1].project_id, campaign_name("hybrid-smoke")),
        )
        db.execute(
            "create table if not exists trials(id text primary key,cost integer,result text)"
        )
        limit = api.bound * 4
        if limit > 60000:
            raise RuntimeError("Smoke test budget exceeded")
        if reserve(db, trial, limit):

            def bounded(role, messages, options, deadline):
                if (
                    len(messages) > 2
                    and sum(m["role"] == "assistant" for m in messages) >= 2
                ):
                    raise ValueError("smoke_call_limit")
                return api(role, messages, options, deadline)

            report = diagnose(item, bounded)
            report["usage"] = api.receipts
            cost = sum(r["cost"] for r in api.receipts)
            report["cost_micro_usd"] = cost
            with db:
                db.execute(
                    "update trials set cost=?,result=? where id=?",
                    (cost, json.dumps(report), trial),
                )
        else:
            report = json.loads(
                db.execute("select result from trials where id=?", (trial,)).fetchone()[
                    0
                ]
            )
        output.write_text(json.dumps(report, indent=2))
        print({k: v for k, v in report.items() if k != "trace"})


if __name__ == "__main__":
    run()
