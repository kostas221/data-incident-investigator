import json
import unittest

import httpx

from investigation import evidence_status, investigate
from quality.live import prepare
from quality.pilot import PilotProvider


class PilotTests(unittest.TestCase):
    def test_budget_and_visibility(self):
        def reply(request):
            payload = json.loads(request.content)
            data = json.loads(payload["messages"][1]["content"])
            evidence = data["evidence"]
            self.assertEqual(set(data), {"axis", "question", "evidence"})
            answer = {
                "status": evidence_status(data["axis"], evidence),
                "evidence_refs": list(evidence),
            }
            return httpx.Response(
                200,
                json={
                    "model": "mock",
                    "usage": {"prompt_tokens": 500, "completion_tokens": 50},
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(answer)},
                        }
                    ],
                },
            )

        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            provider = PilotProvider(client)
            cases = prepare("pilot")
            for case in cases:
                result, _ = investigate(case.report, "team", provider=provider)
                self.assertEqual(result["verdict"], "complete")
                self.assertTrue(all(c["status"] == "OK" for c in result["calls"]))
            self.assertEqual(provider.live_ledger.summary()["settled_micro_usd"], 1120)
            result, _ = investigate(cases[1].report, "team", provider=provider)
            self.assertEqual(len(provider.receipts), 4)
            self.assertEqual(result["calls"][0]["status"], "UNAVAILABLE")
