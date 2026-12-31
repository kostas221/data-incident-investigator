import json
import unittest

from investigation import route_investigation
from quality.discovery import DAYS, FOLDER, SCENARIOS
from quality.explore import HERE, explore, pipeline_agent
from quality.snapshots import materialize


class DiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        materialize(FOLDER, SCENARIOS, DAYS)

    def test_isolated_tools_and_exact_keys(self):
        def pipeline(alert, query):
            self.assertNotIn("effects", alert)
            self.assertNotIn("row_diff", alert)
            with self.assertRaises(ValueError):
                query("control")
            with self.assertRaises(ValueError):
                query("rows")
            return pipeline_agent(alert, query)

        answers = json.loads((HERE / "discovery.labels.json").read_bytes())
        self.assertEqual(set(answers), set(SCENARIOS))
        for uid, answer in answers.items():
            with self.subTest(uid=uid):
                result = explore(uid, pipeline=pipeline)
                self.assertEqual(result["decision"], "team")
                self.assertEqual(result["answer"], answer)
                self.assertEqual(
                    {"/".join(k) for k in result["requested_keys"]}, set(answer[-1])
                )
                self.assertEqual(result["handoff_rows"], len(answer[-1]))

    def test_auto_does_not_read_effect_labels(self):
        inputs = {
            "source_control_cents": [100, 100],
            "row_diff": [{"reason": "amount_mismatch"}],
        }
        decision = route_investigation(inputs, team_enabled=True)
        self.assertEqual(decision.unresolved, ("pipeline",))
        self.assertEqual(decision.route, "single")
        self.assertEqual(
            route_investigation(
                inputs | {"effects": [{"kind": "source_change"}]}, team_enabled=True
            ),
            decision,
        )
        self.assertEqual(
            route_investigation(
                inputs | {"source_control_cents": [100, 101]}, team_enabled=True
            ).route,
            "team",
        )
        self.assertEqual(
            route_investigation(inputs | {"row_diff": []}, team_enabled=True).route,
            "rules",
        )
        self.assertEqual(
            route_investigation(
                inputs | {"source_control_cents": None}, team_enabled=True
            ).route,
            "single",
        )
