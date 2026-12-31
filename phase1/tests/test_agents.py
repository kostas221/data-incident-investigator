import json
import unittest

from quality.agents import solve
from quality.explore import verified_input
from quality.model_eval import API


def call(name, **args):
    return {"id": name, "function": {"name": name, "arguments": json.dumps(args)}}


class AgentTests(unittest.TestCase):
    def test_isolation(self):
        item = verified_input("S201")

        def fake(role, messages, options, deadline):
            if role == "data":
                if len(messages) == 2:
                    return [call("control"), call("staged_daily")]
                return [call("submit", source=800)]
            self.assertNotIn("control", [o["function"]["name"] for o in options])
            return [call("control")]

        self.assertEqual(solve(item, "team", fake)[2], "tool_scope")
        self.assertEqual(
            solve(item, "single", lambda *a: [call("submit")])[2],
            "missing_source_proof",
        )

    def test_caps(self):
        api = API(None, "gpt-5.4-mini")
        with self.assertRaisesRegex(ValueError, "input_limit"):
            api("data", ["x" * 7000], [], 0)
        api.receipts = [{}] * 8
        with self.assertRaisesRegex(ValueError, "call_limit"):
            api("data", [], [], 0)
