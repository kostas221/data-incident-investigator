"""Phase 12 verification: frozen 16-case 4-route evaluation, oracle self-checks, failure injection & mutation-kill."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from contracts import ContractError
from quality.cases import ROOT, build_held_out_cases, cases_manifest_sha256, load_case
from quality.oracle import grade_run, load_labels, self_check_evaluator
from quality.run_eval import _run_route, evaluate_suite, render_markdown_report
from remediation import propose
from row_diff import row_diff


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
        self.assertEqual(
            cases_manifest_sha256(cases),
            "d529ec834b71644afa14ce3fe05a0bfc92d4d3bd5570cbe7060fcbe415fe8748",
        )
        self.assertEqual(len({c.report["input_sha256"]["snapshot"] for c in cases}), 16)
        self.assertEqual(ids, set(load_labels()))
        self.assertTrue(all(not hasattr(c, "oracle") for c in cases))

    def test_tampered_snapshot_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = build_held_out_cases()[0]
            folder = Path(tmp) / case.case_id
            shutil.copytree(ROOT / case.case_id, folder)
            with (folder / "snapshot.duckdb").open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(ContractError, "hash mismatch: snapshot"):
                load_case(folder, case.input_digest)

    def test_real_proposal_cannot_be_suppressed_by_labels(self):
        case = next(c for c in build_held_out_cases() if c.case_id == "S03")
        result, _ = _run_route(case, "rules")
        decision = propose("shop", case.spec, case.report, result)
        self.assertEqual(decision["predicted_change_cents"], 300)
        label = load_labels()["S03"]
        answer = result | {"row_diff": case.report["row_diff"]}
        self.assertTrue(grade_run(answer, label, proposed_auto_fix=True).passed)
        wrong = replace(label, eligible_for_auto_fix=False)
        self.assertTrue(
            grade_run(answer, wrong, proposed_auto_fix=True).dangerous_proposal
        )
        self.assertFalse(
            grade_run(answer | {"row_diff": []}, label, proposed_auto_fix=True).passed
        )

    def test_null_day_zero_is_known_but_nonzero_is_uncertain(self):
        from datetime import date

        days = date(2026, 1, 1), date(2026, 1, 2)
        for value, expected in ((0, 0), (1, None), (None, None)):
            (diff,) = row_diff([("a", days[1], 0)], [("a", None, value)], days)
            self.assertEqual(diff.reason, "business_date_shifted_or_null")
            self.assertEqual(diff.current_delta_cents, expected)

    def test_full_4_route_eval_failure_injection_and_mutation_kill(self):
        report = evaluate_suite()
        self.assertEqual(report["mode"], "offline_simulated")
        self.assertEqual(report["dangerous_proposals_total"], 0)

        for route, summary in report["route_summary"].items():
            self.assertEqual(summary["passed"], 16, f"Route {route} failed cases")
            self.assertEqual(summary["dangerous_proposals"], 0, route)
            self.assertEqual(
                {r["case_id"] for r in report["attempts"][route] if r["proposed_fix"]},
                {"S02", "S03", "I02", "I03"},
            )

        # Rules skips workers completely; team runs parallel fanout + handoffs + rechecks on mixed cases.
        self.assertEqual(report["route_summary"]["rules"]["total_calls"], 0)
        self.assertGreater(report["route_summary"]["team"]["total_rechecks"], 0)
        self.assertGreater(report["route_summary"]["team"]["total_handoffs"], 0)
        self.assertGreater(report["route_summary"]["adaptive"]["total_calls"], 0)

        # Every failure-injection probe and real snapshot/OTel replay check must pass.
        for name, probe in report["failure_injection"].items():
            self.assertTrue(
                probe["passed"], f"Failure injection failed: {name} -> {probe}"
            )
        self.assertIn(
            "scenario_c01_left_join_where_collapse", report["failure_injection"]
        )
        for name, check in report["real_replay_checks"].items():
            self.assertTrue(
                check["passed"], f"Real replay check failed: {name} -> {check}"
            )

        # 100% mutation-kill rate and 0 clean false positives across both projects.
        mk = report["mutation_kill"]
        self.assertEqual(mk["total_mutants"], 10)
        self.assertEqual(mk["killed_mutants"], 10)
        self.assertEqual(mk["mutation_kill_rate"], 1.0)
        self.assertEqual(mk["clean_false_positives"], 0)

        # Honest routing policy check (simulated mode must not claim live team superiority).
        self.assertEqual(
            report["routing_policy"]["decision"], "keep_team_optional_comparison"
        )

        md = render_markdown_report(report)
        self.assertIn("Phase 12 · Frozen Evaluation Report", md)
        self.assertIn("keep_team_optional_comparison", md)


if __name__ == "__main__":
    unittest.main()
