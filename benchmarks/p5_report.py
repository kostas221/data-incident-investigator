"""Reproduce the pre-registered paired and family-level P5 statistics."""

import argparse
import json
import math
import statistics
from collections import defaultdict
from itertools import product
from pathlib import Path


def percentile(values, proportion):
    return sorted(values)[math.ceil(len(values) * proportion) - 1]


def report(directory):
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (directory / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    plan = [tuple(run) for run in summary["meta"]["plan"]]
    observed = [(row["case_id"], row["arch"], row["attempt"]) for row in rows]
    if len(plan) != len(set(plan)) or len(observed) != len(set(observed)) or set(plan) != set(observed):
        raise SystemExit("Incomplete, duplicated or unexpected run keys")

    pairing = summary["baseline_comparison"]
    families = {row["case_id"]: row["family"] for row in rows}
    differences = defaultdict(list)
    for pair in pairing["paired"]:
        differences[families[pair["case_id"]]].append(pair["single_minus_baseline"])

    family_means = {name: statistics.mean(values) for name, values in sorted(differences.items())}
    coverage_complete = len(family_means) == 6 and all(len(values) == 4 for values in differences.values())
    report = {"paired": len(pairing["paired"]), "unpaired": pairing["unpaired"], "family_differences": family_means}
    if coverage_complete:
        means = list(family_means.values())
        boot = sorted(statistics.mean(draw) for draw in product(means, repeat=len(means)))
        report["family_mean_difference"] = statistics.mean(means)
        report["descriptive_family_bootstrap_95"] = [percentile(boot, .025), percentile(boot, .975)]
        report["leave_one_family_out"] = {
            name: statistics.mean(value for other, value in family_means.items() if other != name)
            for name in family_means
        }
    report["case_wins"] = {
        "single": sum(pair["single_minus_baseline"] > 0 for pair in pairing["paired"]),
        "baseline": sum(pair["single_minus_baseline"] < 0 for pair in pairing["paired"]),
        "ties": sum(pair["single_minus_baseline"] == 0 for pair in pairing["paired"]),
    }

    report["architectures"] = {}
    for arch in ("baseline", "single"):
        attempts = [row for row in rows if row["arch"] == arch]
        times = [row["seconds"] for row in attempts]
        stats = summary["per_arch"][arch]
        report["architectures"][arch] = {
            "success": stats["success"], "runs": stats["runs"],
            "diagnostics": stats["diagnostics"],
            "mean_attribution_error_cents": stats["mean_attribution_error_cents"],
            "p50_seconds": statistics.median(times), "p95_seconds": percentile(times, .95),
            "cost_usd": stats["total_cost_usd"], "cost_per_success_usd": stats["cost_per_success_usd"],
            "rejected_claims": sum(row["rejected_claims"] for row in attempts),
            "model_calls": sum(row["calls"] for row in attempts),
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("eval_dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.eval_dir), indent=2, ensure_ascii=False))
