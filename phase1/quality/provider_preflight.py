"""Check the frozen pilot configuration without creating a completion."""

import argparse
import json

import httpx

from cost_ledger import BudgetLimits
from provider_profile import (
    API_URL,
    INPUT,
    MAX_CALLS,
    MODEL,
    OUTPUT,
    PRICE,
    PRICING_VERSION,
    RUN_LIMIT,
    SLOT_RESERVATION,
    build_request,
)
from quality.pilot import key


def plan(runs=6, *, rpm=None, tpm=None):
    payload = json.loads(build_request(MODEL, [], []))
    bound = PRICE.estimate_max_micro_usd(
        estimated_input_tokens=INPUT, max_output_tokens=OUTPUT
    )
    if bound > SLOT_RESERVATION or MAX_CALLS * SLOT_RESERVATION > RUN_LIMIT:
        raise ValueError("Provider profile exceeds the local run cap")
    calls = runs * MAX_CALLS
    tokens = calls * (INPUT + OUTPUT)
    limits = BudgetLimits.configured()
    return {
        "snapshot": MODEL,
        "pricing_version": PRICING_VERSION,
        "endpoint": API_URL + "/chat/completions",
        "parameters": {
            k: payload[k]
            for k in (
                "reasoning_effort",
                "max_completion_tokens",
                "temperature",
                "store",
                "tool_choice",
                "service_tier",
            )
        },
        "price_micro_usd_per_million": {
            "input": PRICE.input_micro_usd_per_1m,
            "cached_input": PRICE.cached_input_micro_usd_per_1m,
            "output_including_reasoning": PRICE.output_micro_usd_per_1m,
        },
        "max_calls_per_run": MAX_CALLS,
        "estimated_input_token_envelope": INPUT,
        "calculated_call_bound_micro_usd": bound,
        "reserved_per_call_micro_usd": SLOT_RESERVATION,
        "run_limit_micro_usd": RUN_LIMIT,
        "planned_runs": runs,
        "campaign_upper_reservation_micro_usd": calls * SLOT_RESERVATION,
        "configured_ledger_limits_micro_usd": vars(limits),
        "scenario_if_all_calls_fall_in_one_minute": {
            "requests": calls,
            "tokens": tokens,
            "within_supplied_rpm": None if rpm is None else calls <= rpm,
            "within_supplied_tpm": None if tpm is None else tokens <= tpm,
        },
    }


def check_access(client):
    """The Models endpoint checks visibility, without generating tokens."""
    try:
        response = client.get(API_URL + "/models/" + MODEL)
        if response.status_code != 200:
            return {"visible": False, "http": response.status_code}
        return {"visible": response.json().get("id") == MODEL, "http": 200}
    except (httpx.HTTPError, ValueError, AttributeError):
        return {"visible": False, "error": "model_metadata_unavailable"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-access",
        action="store_true",
        help="Make one metadata GET with the configured project key",
    )
    parser.add_argument("--runs", type=int, default=6)
    parser.add_argument(
        "--rpm", type=int, help="Model RPM from the project Limits page"
    )
    parser.add_argument(
        "--tpm", type=int, help="Model TPM from the project Limits page"
    )
    args = parser.parse_args()
    if args.runs < 1 or any(n is not None and n < 0 for n in (args.rpm, args.tpm)):
        parser.error("Use positive runs and nonnegative project limits")
    report = plan(args.runs, rpm=args.rpm, tpm=args.tpm)
    access = None
    if args.check_access:
        try:
            token = key()
        except (OSError, ValueError):
            parser.error("OPENAI_API_KEY is unavailable in phase1/.env")
        with httpx.Client(
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            follow_redirects=False,
            timeout=15,
        ) as client:
            access = check_access(client)
    report["model_access"] = access
    print(json.dumps(report, indent=2))
    return 1 if access is not None and not access["visible"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
