import json
import unittest

from investigation import investigate, offline_provider
from quality.live import prepare
from runtime_guards import ProviderResponse


class RecheckTests(unittest.TestCase):
    def test_refutation_before_row_visibility_is_provisional(self):
        for case in prepare("comparison"):
            if case.case_id not in {"S57", "S86"}:
                continue
            for mode in ("team", "auto"):
                with self.subTest(case=case.case_id, mode=mode):
                    seen = {}

                    def provider(request, seen=seen):
                        task = request.assignment
                        seen[task.axis, task.turn] = set(request.evidence)
                        response = offline_provider(request)
                        if task.axis == "pipeline" and task.turn == 1:
                            raw = json.loads(response.raw_json)
                            raw["status"] = "refuted"
                            return ProviderResponse(json.dumps(raw), 0, 0)
                        return response

                    result, _ = investigate(
                        case.report, mode, team_enabled=True, provider=provider
                    )
                    self.assertEqual(result["rechecks"], 1)
                    self.assertEqual(seen["pipeline", 1], {"version_comparison"})
                    self.assertEqual(
                        seen["pipeline", 3],
                        {"version_comparison", "affected_keys", "source_control"},
                    )
                    self.assertEqual(result["verdict"], "complete")
                    self.assertEqual(result["accepted_effects"], case.report["effects"])
