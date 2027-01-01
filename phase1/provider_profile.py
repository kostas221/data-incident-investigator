"""Pinned OpenAI Chat Completions profile for the Hybrid pilot."""

import json

from dii_v1_1_kit.reservations import ModelPricing

MODEL = "gpt-5.4-mini-2026-03-17"
LEGACY_SNAPSHOT = "gpt-4.1-mini-2025-04-14"
PRICE = ModelPricing(MODEL, 750_000, 75_000, 4_500_000, 4_500_000)
PRICING_VERSION = "openai-standard-2027-01-01"
INPUT = 6144
OUTPUT = 384
MAX_CALLS = 8
SLOT_RESERVATION = 7500
RUN_LIMIT = 60000
REASONING_EFFORT = "none"
FRAMING_ALLOWANCE = 512
API_URL = "https://api.openai.com/v1"


def build_request(model, messages, tools):
    """Build the exact payload and check its serialized UTF-8 size before dispatch."""
    if model not in {MODEL, LEGACY_SNAPSHOT}:
        raise ValueError("unpriced_model")
    body = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "required",
        "store": False,
        "max_completion_tokens": OUTPUT,
        "temperature": 0,
        "service_tier": "default",
    }
    if model == MODEL:
        body["reasoning_effort"] = REASONING_EFFORT
    content = json.dumps(
        body, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    if len(content) > INPUT - FRAMING_ALLOWANCE:
        raise ValueError("input_limit")
    return content


def receipt_usage(payload, price, model):
    if (
        payload.get("model") != model
        or payload.get("service_tier", "default") != "default"
    ):
        raise ValueError("unpriced_response")
    usage = payload["usage"]
    total = usage["prompt_tokens"]
    output = usage["completion_tokens"]
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    reasoning = (usage.get("completion_tokens_details") or {}).get(
        "reasoning_tokens", 0
    )
    if (
        any(type(n) is not int for n in (total, output, cached, reasoning))
        or not 0 <= cached <= total
        or total <= 0
        or not 0 <= reasoning <= output
    ):
        raise ValueError("invalid_usage")
    receipt = {
        "model": model,
        "input": total,
        "cached": cached,
        "output": output,
        "reasoning_tokens": reasoning,
        "pricing_version": PRICING_VERSION,
        # Completion tokens already include reasoning tokens.
        "cost": price.compute_actual_micro_usd(
            uncached_input_tokens=total - cached,
            cached_input_tokens=cached,
            output_tokens=output,
        ),
    }
    if total > INPUT or output > OUTPUT or (model == MODEL and reasoning):
        receipt["error"] = "usage_limit"
    return receipt


def rate_limits(headers):
    result = {}
    for metric in (
        "limit-requests",
        "limit-tokens",
        "remaining-requests",
        "remaining-tokens",
    ):
        value = headers.get("x-ratelimit-" + metric, "")
        if value.isascii() and value.isdecimal() and len(value) <= 16:
            result[metric] = int(value)
    return result
