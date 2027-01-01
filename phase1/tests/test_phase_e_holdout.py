"""Phase E tests: reproducibility, oracle self-checks, route coverage, bootstrap CIs, and zero-spend gates."""
from __future__ import annotations

import unittest

from quality.holdout_v3 import (
    HOLDOUT_SEED,
    generate_holdout_suite,
    oracle_self_check,
    render_markdown,
    run_holdout_evaluation,
)


class PhaseEHoldoutTests(unittest.TestCase):
    def test_deterministic_manifest_and_counts(self):
        r1 = run_holdout_evaluation()
        r2 = run_holdout_evaluation()
        self.assertEqual(r1["manifest"]["cases_sha256"], r2["manifest"]["cases_sha256"])
        self.assertEqual(r1["manifest"]["labels_sha256"], r2["manifest"]["labels_sha256"])
        self.assertEqual(r1["manifest"]["case_count"], 36)
        self.assertEqual(r1["manifest"]["out_of_profile_count"], 6)
        self.assertEqual(r1["manifest"]["total_route_runs"], 360)
        self.assertEqual(r1["cost_envelope_usd"]["spent_in_this_offline_run"], 0.0)
        self.assertEqual(r1["seed"], HOLDOUT_SEED)

    def test_oracle_self_check_and_all_gates_pass(self):
        probes = oracle_self_check()
        self.assertTrue(all(probes.values()), probes)

        report = run_holdout_evaluation()
        self.assertTrue(all(report["gate_checks"].values()), report["gate_checks"])
        self.assertGreater(report["paired_auto_vs_team"]["total_simulated_cost_savings_pct"], 20.0)
        low, high = report["paired_auto_vs_team"]["savings_ci95_micro_usd"]
        self.assertGreater(low, 0.0)
        self.assertGreaterEqual(high, low)

        md = render_markdown(report)
        self.assertIn("offline_simulated", md)
        self.assertIn("Limitations", md)

    def test_three_projects_balanced_across_six_families(self):
        cases, labels = generate_holdout_suite()
        self.assertEqual(len(cases), len(labels))
        by_project = {}
        for c in cases:
            by_project[c.project_id] = by_project.get(c.project_id, 0) + 1
        self.assertEqual(by_project, {"shop": 12, "invoices": 12, "jaffle_orders": 12})


if __name__ == "__main__":
    unittest.main()
