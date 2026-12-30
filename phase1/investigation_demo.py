"""Run offline LangGraph comparisons on the same locked incident and export OTLP JSON."""
import argparse
import json
from pathlib import Path

from contract_attribution import PROJECT, REPO, analyze
from contracts import json_object
from investigation import investigate, offline_provider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, default=REPO / "demo/case_004")
    parser.add_argument("--spec", type=Path, default=PROJECT / "projects/shop.json")
    parser.add_argument("--metric-sql", type=Path, default=REPO / "dbt_project/models/fct_daily_revenue.sql")
    parser.add_argument("--lock", type=Path, default=PROJECT / "projects/case_004.lock.json")
    parser.add_argument("--mode", choices=("compare", "auto", "rules", "single", "team"), default="compare")
    parser.add_argument("--enable-team", action="store_true", help="Enable adaptive team routing for local experiments")
    parser.add_argument("--timeout-worker", choices=("data", "pipeline"), help="Simulate an unavailable team worker")
    parser.add_argument("--output", type=Path, help="Write the report and OTLP payload to a new JSON file")
    parser.add_argument("--trace-output", type=Path, help="Write the standalone OTLP payload to a new JSON file")
    args = parser.parse_args()
    if args.timeout_worker and args.mode not in {"compare", "team"}:
        parser.error("--timeout-worker requires compare or team mode")
    if args.output and args.trace_output and args.output.resolve() == args.trace_output.resolve():
        parser.error("--output and --trace-output require different paths")
    inputs = analyze(args.case, args.spec, args.metric_sql, json_object(args.lock.read_bytes()))
    modes = ("rules", "single", "team") if args.mode == "compare" else (args.mode,)

    def simulate(request):
        if request.assignment.role == args.timeout_worker:
            raise TimeoutError("Simulated worker timeout")
        return offline_provider(request)

    output = {"scenario": "simulated_timeout" if args.timeout_worker else "offline_simulation", "runs": [],
              "otlp": {"resourceSpans": []}}
    for mode in modes:
        report, trace = investigate(inputs, mode, team_enabled=args.enable_team, provider=simulate)
        output["runs"].append(report)
        output["otlp"]["resourceSpans"].extend(trace.otlp_payload()["resourceSpans"])
    payload = json.dumps(output, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            file.write(payload)
    else:
        print(payload, end="")
    if args.trace_output:
        with args.trace_output.open("x", encoding="utf-8") as file:
            file.write(json.dumps(output["otlp"], indent=2) + "\n")


if __name__ == "__main__":
    main()
