"""Post-hoc ablation. Replay only requested projections, keep model key/reason answers."""

import json
from collections import defaultdict

from quality.explore import tools, verified_input
from quality.model_eval import HERE, ROOT


def daily(rows):
    totals = defaultdict(lambda: [0, 0])
    for *_, day, value in rows:
        totals[day][0] += value
        totals[day][1] += 1
    return [[day, *totals[day]] for day in sorted(totals)]


def replay(item, trial):
    folder, spec, alert = item
    seen = {t["tool"] for calls in trial["tools"].values() for t in calls}
    if (
        not trial["answer"]
        or not {"control", "published_rows"} <= seen
        or not seen & {"staged_rows", "request_staged_rows"}
    ):
        raise ValueError("Incomplete trace")
    source = tools(folder, spec, "data", [])
    pipeline = tools(folder, spec, "pipeline", [])

    def read(q):
        return q(
            "rows", [list(k) for k in sorted({tuple(r[:-1]) for r in q("signatures")})]
        )

    staged = daily(read(source))
    published = daily(read(pipeline))
    if [r[0] for r in staged] != [
        alert["baseline_period"],
        alert["current_period"],
    ] or published[-1][:2] != [alert["current_period"], alert["observed_cents"]]:
        raise ValueError("Period mismatch")
    delta = staged[1][1] - staged[0][1] if source("control") == staged else None
    impact = published[-1][1] - staged[-1][1]
    return [
        delta,
        impact,
        alert["delta_cents"] - (delta or 0) - impact,
        trial["answer"][3],
    ]


if __name__ == "__main__":
    labels = json.loads((HERE / "discovery.labels.json").read_bytes())
    inputs = {k: verified_input(k) for k in labels}
    output = []
    for trial in json.loads((ROOT / "models-v1.json").read_bytes()):
        uid = trial["case"]
        answer = replay(inputs[uid], trial)
        output.append(
            {
                "case": uid,
                "model": trial["model"],
                "route": trial["route"],
                "answer": answer,
                "offline_pass": answer == labels[uid],
            }
        )
    (ROOT / "offline-math.json").write_text(json.dumps(output, indent=2))
    print(sum(r["offline_pass"] for r in output))
