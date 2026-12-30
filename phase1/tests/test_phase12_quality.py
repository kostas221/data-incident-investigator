"""Phase 12 verification: frozen 16-case 4-route evaluation, oracle self-checks, failure injection & mutation-kill."""
from __future__ import annotations

import unittest

from quality.cases import build_held_out_cases, cases_manifest_sha256
from quality.oracle import self_check_evaluator
from quality.run_eval import evaluate_suite, render_markdown_report


class Phase12QualitySuite(unittest.TestCase):
    def test_evaluator_self_checks_catch_deceptive_answers(self):
        checks = self_check_evaluator()
        self.assertTrue(all(checks.values()))

    def test_held_out_manifest_is_frozen_and_distinct_from_dev_cases(self):
        cases = build_held_out_cases()
        self.assertEqual(len(cases), 16)
        self.assertEqual(sum(1 for c in cases if c.family == "shop"), 8)
        self.assertEqual(sum(1 for c in cases if c.family == "invoices"), 8)
        ids = {c.case_id for c in cases}
        for dev_id in ("case_004", "B01", "B02", "B03"):
            self.assertNotIn(dev_id, ids)
        self.assertEqual(cases_manifest_sha256(cases), cases_manifest_sha256(build_held_out_cases()))

    def test_full_4_route_eval_failure_injection_and_mutation_kill(self):
        report = evaluate_suite()
        self.assertEqual(report["mode"], "offline_simulated")
        self.assertEqual(report["dangerous_proposals_total"], 0)

        for route, summary in report["route_summary"].items():
            self.assertEqual(summary["passed"], 16, f"Route {route} failed cases")
            self.assertEqual(summary["dangerous_proposals"], 0, route)

        # Rules skips workers completely; team runs parallel fanout + handoffs + rechecks on mixed cases.
        self.assertEqual(report["route_summary"]["rules"]["total_calls"], 0)
        self.assertGreater(report["route_summary"]["team"]["total_rechecks"], 0)
        self.assertGreater(report["route_summary"]["team"]["total_handoffs"], 0)
        self.assertGreater(report["route_summary"]["adaptive"]["total_calls"], 0)

        # Every failure-injection probe and real snapshot/OTel replay check must pass.
        for name, probe in report["failure_injection"].items():
            self.assertTrue(probe["passed"], f"Failure injection failed: {name} -> {probe}")
        self.assertIn("scenario_c01_left_join_where_collapse", report["failure_injection"])
        for name, check in report["real_replay_checks"].items():
            self.assertTrue(check["passed"], f"Real replay check failed: {name} -> {check}")

        # 100% mutation-kill rate and 0 clean false positives across both projects.
        mk = report["mutation_kill"]
        self.assertEqual(mk["total_mutants"], 10)
        self.assertEqual(mk["killed_mutants"], 10)
        self.assertEqual(mk["mutation_kill_rate"], 1.0)
        self.assertEqual(mk["clean_false_positives"], 0)

        # Honest routing policy check (simulated mode must not claim live team superiority).
        self.assertEqual(report["routing_policy"]["decision"], "keep_team_optional_comparison")

        md = render_markdown_report(report)
        self.assertIn("Phase 12 · Frozen Evaluation Report", md)
        self.assertIn("keep_team_optional_comparison", md)


if __name__ == "__main__":
    unittest.main()
