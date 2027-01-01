import json
import time
import unittest
from unittest.mock import Mock

import httpx

from provider_profile import MODEL, PRICE, build_request, receipt_usage
from quality.model_eval import API
from quality.provider_preflight import check_access, plan


def completion(*, model=MODEL, tier="default", finish="tool_calls"):
    return {
        "model": model,
        "service_tier": tier,
        "usage": {
            "prompt_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 500},
            "completion_tokens": 100,
        },
        "choices": [{"finish_reason": finish, "message": {"tool_calls": []}}],
    }


class ProviderProfileTests(unittest.TestCase):
    def test_exact_wire_parameters_and_confirmed_receipt(self):
        requests = []

        def reply(request):
            requests.append(request)
            return httpx.Response(
                200,
                json=completion(finish="length"),
                headers={
                    "x-ratelimit-limit-requests": "100",
                    "x-ratelimit-remaining-tokens": "5000",
                },
            )

        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            costs = Mock()
            api = API(client, "gpt-5.4-mini", costs)
            self.assertIsNone(api("data", [], [], time.monotonic() + 30))
        payload = json.loads(requests[0].content)
        self.assertEqual(payload["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["max_completion_tokens"], 384)
        self.assertEqual(payload["service_tier"], "default")
        self.assertIs(payload["store"], False)
        self.assertEqual(api.receipts[0]["error"], "output_limit")
        self.assertEqual(
            api.receipts[0]["rate_limits"],
            {"limit-requests": 100, "remaining-tokens": 5000},
        )
        costs.reserve.assert_called_once_with(6336)
        costs.settle.assert_called_once_with(costs.reserve.return_value, 863)

    def test_reasoning_is_already_in_completion_cost(self):
        payload = completion()
        payload["usage"]["completion_tokens_details"] = {"reasoning_tokens": 25}
        receipt = receipt_usage(payload, PRICE, MODEL)
        self.assertEqual(receipt["cost"], 863)
        self.assertEqual(receipt["reasoning_tokens"], 25)
        self.assertEqual(receipt["error"], "usage_limit")

    def test_oversize_and_expired_request_never_reserve_or_dispatch(self):
        client = Mock()
        costs = Mock()
        api = API(client, MODEL, costs)
        with self.assertRaisesRegex(ValueError, "input_limit"):
            api("data", [{"content": "😀" * 1500}], [], time.monotonic() + 30)
        with self.assertRaisesRegex(ValueError, "deadline"):
            api("data", [], [], time.monotonic() - 1)
        with self.assertRaisesRegex(ValueError, "unpriced_model"):
            build_request("unknown-snapshot", [], [])
        costs.reserve.assert_not_called()
        client.post.assert_not_called()

    def test_drift_and_rate_limit_keep_reservation_unsettled(self):
        cases = [
            (200, completion(model="gpt-5.4-mini-other"), "unpriced_response"),
            (200, completion(tier="flex"), "unpriced_response"),
            (429, {}, "rate_limited"),
        ]
        for status, payload, reason in cases:
            with self.subTest(reason=reason, payload=payload):
                client = Mock()
                client.post.return_value = httpx.Response(status, json=payload)
                costs = Mock()
                api = API(client, MODEL, costs)
                with self.assertRaisesRegex(ValueError, reason):
                    api("data", [], [], time.monotonic() + 30)
                client.post.assert_called_once()
                costs.reserve.assert_called_once()
                costs.settle.assert_not_called()

    def test_metadata_probe_is_get_only_and_plan_reports_missing_limits(self):
        client = Mock()
        client.get.return_value = httpx.Response(200, json={"id": MODEL})
        self.assertEqual(check_access(client), {"visible": True, "http": 200})
        self.assertEqual(client.get.call_args.args[0].rsplit("/", 1)[1], MODEL)
        client.post.assert_not_called()
        report = plan(rpm=47)["scenario_if_all_calls_fall_in_one_minute"]
        self.assertFalse(report["within_supplied_rpm"])
        self.assertIsNone(report["within_supplied_tpm"])
