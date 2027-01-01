"""Explicit paid discovery comparison, persisted per trial."""

import json
import sqlite3
import time
from threading import Lock

import httpx

from cost_ledger import EvaluationCosts, campaign_name, evaluation_store
from provider_profile import (
    API_URL,
    INPUT,
    LEGACY_SNAPSHOT,
    MAX_CALLS,
    MODEL,
    OUTPUT,
    build_request,
    rate_limits,
    receipt_usage,
)
from provider_profile import (
    PRICE as MINI_PRICE,
)
from quality.agents import solve
from quality.compare import reserve
from quality.discovery import FOLDER, SCENARIOS
from quality.explore import HERE, verified_input
from quality.pilot import PRICE, key

PRICES = {
    "gpt-4.1-mini": PRICE,
    "gpt-5.4-mini": MINI_PRICE,
}
ROOT = FOLDER.parent


class API:
    def __init__(self, client, model, costs=None):
        self.client = client
        self.model = MODEL if model in {MODEL, "gpt-5.4-mini"} else LEGACY_SNAPSHOT
        if model not in PRICES and model != MODEL:
            raise ValueError("unpriced_model")
        self.price = MINI_PRICE if self.model == MODEL else PRICE
        self.costs = costs
        self.receipts = []
        self.lock = Lock()
        self.bound = self.price.estimate_max_micro_usd(
            estimated_input_tokens=INPUT, max_output_tokens=OUTPUT
        )

    def __call__(self, role, messages, options, deadline):
        body = build_request(self.model, messages, options)
        row = {"role": role, "cost": self.bound}
        with self.lock:
            if len(self.receipts) >= MAX_CALLS:
                raise ValueError("call_limit")
            if time.monotonic() >= deadline:
                raise ValueError("deadline")
            reservation = self.costs.reserve(self.bound) if self.costs else None
            if time.monotonic() >= deadline:
                if reservation is not None:
                    self.costs.settle(reservation, 0)
                raise ValueError("deadline")
            self.receipts.append(row)
        try:
            response = self.client.post(
                API_URL + "/chat/completions",
                content=body,
                headers={"Content-Type": "application/json"},
                timeout=max(0.1, min(25, deadline - time.monotonic())),
            )
            row["http"] = response.status_code
            row["rate_limits"] = rate_limits(response.headers)
            if response.status_code != 200:
                row["error"] = "rate_limited" if response.status_code == 429 else "provider_error"
                raise ValueError(row["error"])
            obj = response.json()
            row.update(receipt_usage(obj, self.price, self.model))
            if reservation is not None:
                self.costs.settle(reservation, row["cost"])
            choices = obj.get("choices")
            choice = choices[0] if isinstance(choices, list) and choices else None
            if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
                row["error"] = "invalid_completion"
            elif choice.get("finish_reason") == "length":
                row["error"] = "output_limit"
            return None if row.get("error") else choice["message"].get("tool_calls")
        except httpx.HTTPError:
            raise ValueError("transport") from None


def run(db, client, ledger):
    db.execute(
        "create table if not exists trials(id text primary key,cost integer,result text)"
    )
    labels = json.loads((HERE / "discovery.labels.json").read_bytes())
    for i, uid in enumerate(SCENARIOS):
        item = verified_input(uid)
        for j, route in enumerate(
            ("single", "team") if i % 2 == 0 else ("team", "single")
        ):
            for model in list(PRICES)[:: 1 if (i + j) % 2 == 0 else -1]:
                trial = f"{uid}-{route}-{model}"
                costs = EvaluationCosts(
                    ledger, item[1].project_id, campaign_name("discovery")
                )
                api = API(client, model, costs)
                limit = api.bound * (8 if route == "team" else 4)
                if not reserve(db, trial, limit):
                    continue
                start = time.monotonic()
                answer, trace, error = solve(item, route, api)
                cost = sum(r["cost"] for r in api.receipts)
                row = {
                    "case": uid,
                    "route": route,
                    "model": model,
                    "cost_micro_usd": cost,
                    "seconds": round(time.monotonic() - start, 3),
                    "answer": answer,
                    "passed": answer == labels[uid],
                    "tools": trace,
                    "error": error,
                    "usage": api.receipts,
                }
                with db:
                    db.execute(
                        "update trials set cost=?,result=? where id=?",
                        (cost, json.dumps(row), trial),
                    )
                print(trial, row["passed"], cost, error, flush=True)
                if cost > limit or any("input" not in r for r in api.receipts):
                    print(api.receipts)
                    raise RuntimeError("Inspect provider before continuing")
    rows = [
        json.loads(r[0]) for r in db.execute("select result from trials order by rowid")
    ]
    (ROOT / "models-v1.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    with (
        evaluation_store() as ledger,
        sqlite3.connect(ROOT / "models-v1.sqlite") as db,
        httpx.Client(
            headers={"Authorization": "Bearer " + key()}, trust_env=False
        ) as client,
    ):
        run(db, client, ledger)
