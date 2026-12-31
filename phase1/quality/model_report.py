"""Audit stored answers without new model calls."""

import csv
import json
from statistics import median

from quality.model_eval import HERE, PRICES, ROOT, SCENARIOS


def export():
    rows = json.loads((ROOT / "models-v1.json").read_bytes())
    labels = json.loads((HERE / "discovery.labels.json").read_bytes())
    assert len(rows) == 32
    assert {(r["case"], r["route"], r["model"]) for r in rows} == {
        (k, t, m) for k in SCENARIOS for t in ("team", "single") for m in PRICES
    }
    names = ["source", "impact", "residual", "keys_and_reasons"]
    for row in rows:
        truth = labels[row["case"]]
        assert row["passed"] == (row["answer"] == truth)
        for i, k in enumerate(names):
            row[k] = bool(row["answer"] and row["answer"][i] == truth[i])
    with (ROOT / "models-v1.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "case",
                "model",
                "route",
                "passed",
                *names,
                "seconds",
                "cost_micro_usd",
                "error",
            ],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)
    for model in PRICES:
        for route in ["single", "team"]:
            group = [r for r in rows if r["model"] == model and r["route"] == route]
            print(
                model,
                route,
                {k: sum(r[k] for r in group) for k in ["passed", *names]},
                median(r["seconds"] for r in group),
                sum(r["cost_micro_usd"] for r in group),
            )
    usage = [u for r in rows for u in r["usage"]]
    print(
        len(usage),
        sum(u["input"] + u["output"] for u in usage),
        sum(u["cost"] for u in usage),
        {u["model"] for u in usage},
    )
    print("errors", [(r["case"], r["error"]) for r in rows if r["error"]])
    print(
        "handoffs",
        sum(
            t["tool"] == "request_staged_rows"
            for r in rows
            for t in r["tools"].get("pipeline", [])
        ),
    )


if __name__ == "__main__":
    export()
