"""Explicit paid discovery comparison, persisted per trial."""

import json
import sqlite3
import time
from threading import Lock

import httpx

from dii_v1_1_kit.reservations import ModelPricing
from quality.agents import solve
from quality.compare import reserve
from quality.discovery import FOLDER, SCENARIOS
from quality.explore import HERE, verified_input
from quality.pilot import PRICE, key

PRICES = {
    "gpt-4.1-mini": PRICE,
    "gpt-5.4-mini": ModelPricing("gpt-5.4-mini", 750000, 75000, 4500000, 4500000),
}
ROOT = FOLDER.parent
INPUT = 6144
OUTPUT = 384


class API:
    def __init__(self, client, model):
        self.client = client
        self.model = model
        self.price = PRICES[model]
        self.receipts = []
        self.lock = Lock()
        self.bound = self.price.estimate_max_micro_usd(
            estimated_input_tokens=INPUT, max_output_tokens=OUTPUT
        )

    def __call__(self, role, messages, options, deadline):
        body = {
            "model": self.model,
            "messages": messages,
            "tools": options,
            "tool_choice": "required",
            "store": False,
            "max_completion_tokens": OUTPUT,
            "temperature": 0,
        }
        if self.model.startswith("gpt-5"):
            body["reasoning_effort"] = "none"
        if len(json.dumps(body, separators=(",", ":"))) > INPUT - 512:
            raise ValueError("input_limit")
        row = {"role": role, "cost": self.bound}
        with self.lock:
            if len(self.receipts) >= 8:
                raise ValueError("call_limit")
            self.receipts.append(row)
        try:
            response = self.client.post(
                "https://api.openai.com/v1/chat/completions",
                json=body,
                timeout=max(0.1, min(25, deadline - time.monotonic())),
            )
            row["http"] = response.status_code
            if response.status_code != 200:
                row["error"] = response.json().get("error", {}).get("code")
                raise ValueError("provider_error")
            obj = response.json()
            usage = obj["usage"]
            total = usage["prompt_tokens"]
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            output = usage["completion_tokens"]
            if not (0 <= cached <= total and total > 0 and output >= 0):
                raise ValueError("invalid_usage")
            row.update(
                model=obj["model"],
                input=total,
                cached=cached,
                output=output,
                cost=self.price.compute_actual_micro_usd(
                    uncached_input_tokens=total - cached,
                    cached_input_tokens=cached,
                    output_tokens=output,
                ),
            )
            choice = obj["choices"][0]
            if choice["finish_reason"] == "length":
                raise ValueError("output_limit")
            return choice["message"].get("tool_calls")
        except httpx.HTTPError:
            raise ValueError("transport") from None


def run(db, client):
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
                api = API(client, model)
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
        sqlite3.connect(ROOT / "models-v1.sqlite") as db,
        httpx.Client(
            headers={"Authorization": "Bearer " + key()}, trust_env=False
        ) as client,
    ):
        run(db, client)
