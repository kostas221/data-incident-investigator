import json
import unittest
from unittest.mock import patch

import hybrid
from hybrid import diagnose
from quality.explore import HERE, verified_input
from tests.test_agents import call


def fake(label, status, mutation=None):
    def invoke(role, messages, options, deadline):
        refs = (
            ["control", "staged_daily"]
            if role == "data"
            else ["request_staged_rows", "published_rows"]
        )
        if len(messages) == 2:
            return [call(n) for n in refs]
        if role == "data":
            return [call("submit", control_status=status, citations=refs)]
        payload = {
            "changes": [{"key": k, "reason": v} for k, v in label[-1].items()],
            "citations": refs,
        }
        if mutation:
            mutation(payload)
        return [call("submit", **payload)]

    return invoke


class HybridTest(unittest.TestCase):
    def test_exact_and_reject(self):
        labels = json.loads((HERE / "discovery.labels.json").read_bytes())
        for uid, label in labels.items():
            item = verified_input(uid)
            status = (
                "verified"
                if label[0] is not None
                else "mismatch"
                if uid == "S205"
                else "missing"
            )
            report = diagnose(item, fake(label, status))
            self.assertTrue(report["verified"], report)
            calc = report["calculation"]
            self.assertEqual(
                [calc[k] for k in ("source_cents", "impact_cents", "residual_cents")],
                label[:3],
            )
            self.assertEqual(
                report["verdict"],
                "partial"
                if uid in {"S203", "I204", "S205", "I206", "S207"}
                else "complete",
            )
        for mutation in (
            lambda p: p.update(impact=0),
            lambda p: p.update(citations=["control"]),
            lambda p: p["changes"].pop(),
            lambda p: p["changes"][0].update(reason="fanout"),
        ):
            report = diagnose(item, fake(label, status, mutation))
            self.assertFalse(report["verified"])
            self.assertNotIn("calculation", report)

    def test_equal_totals_do_not_hide_changed_tool_evidence(self):
        item = verified_input("I202")
        label = json.loads((HERE / "discovery.labels.json").read_bytes())["I202"]
        decision, audit, error = hybrid.solve(
            item, "team", fake(label, "verified"), grounded=True
        )
        self.assertIsNone(error)
        rows = hybrid.evidence(audit)["published_rows"]
        rows[-1][-1] += 1
        rows[-2][-1] -= 1
        with patch("hybrid.solve", return_value=(decision, audit, None)):
            report = diagnose(item, None)
        self.assertFalse(report["verified"])
        self.assertEqual(report["reason"], "changed_projection")

    def test_wrong_control_blocks_diagnosis(self):
        item = verified_input("I202")
        label = json.loads((HERE / "discovery.labels.json").read_bytes())["I202"]
        report = diagnose(item, fake(label, "mismatch"))
        self.assertEqual(report["reason"], "unsupported_control")
        self.assertNotIn("calculation", report)
