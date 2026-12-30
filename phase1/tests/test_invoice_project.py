"""Independently specified expectations for the second dbt project."""
import unittest

from contract_attribution import select_sql
from contracts import ContractError, ProjectSpec, json_object, relation
from dii_v1_1_kit import verify_patch_is_join_only
from invoice_demo import BROKEN, CORRECT, INVOICES, SPEC, exercise_version, run_fixture


def fixture(case_id):
    return json_object((INVOICES / "fixtures" / f"{case_id}.json").read_bytes())


class InvoiceProject(unittest.TestCase):
    def test_invoice_id_collision_is_reproduced_and_repaired(self):
        outcome = run_fixture(fixture("B01"))
        report = outcome["invoice_id_only"]["attribution"]
        broken = outcome["invoice_id_only"]["dbt_test"]
        fixed = outcome["composite_join"]["dbt_test"]
        self.assertEqual(report["verdict"], "complete")
        self.assertEqual(report["first_row_contract_violation"], "main.int_invoices_with_payments")
        self.assertEqual(report["observed_delta_cents"], 31_500)
        self.assertEqual(report["residual_cents"], 0)
        self.assertEqual(report["effects"], [
            {"kind": "pipeline_version_effect", "cents": 19_500},
            {"kind": "source_change", "cents": 12_000},
        ])
        self.assertEqual(report["matrix_cents"], {
            "old_on_baseline_cents": 10_000, "new_on_baseline_cents": 10_000,
            "old_on_current_cents": 22_000, "new_on_current_cents": 41_500,
        })
        self.assertEqual([(row["key"], row["reason"], row["current_delta_cents"])
                          for row in report["row_diff"]], [
            (("north", "INV-42"), "fanout", 12_000),
            (("south", "INV-42"), "fanout", 7_500),
        ])
        self.assertEqual(broken["status"], "fail")
        self.assertEqual(broken["failures"], [
            {"key": ["north", "INV-42"], "expected_rows": 1, "observed_rows": 2,
             "delta_cents": 12_000, "reason": "composite_key_fanout_duplicate"},
            {"key": ["south", "INV-42"], "expected_rows": 1, "observed_rows": 2,
             "delta_cents": 7_500, "reason": "composite_key_fanout_duplicate"},
        ])
        self.assertEqual(fixed["status"], "pass")
        self.assertEqual(fixed["failures"], [])
        self.assertEqual(broken["daily_invoiced_cents"], {"2026-12-05": 10_000, "2026-12-12": 41_500})
        self.assertEqual(fixed["daily_invoiced_cents"], {"2026-12-05": 10_000, "2026-12-12": 22_000})
        self.assertEqual(fixed["enriched_payments"], [
            {"key": ["north", "INV-17"], "settled_payment_count": 1, "settled_payment_cents": 4_000},
            {"key": ["north", "INV-42"], "settled_payment_count": 2, "settled_payment_cents": 5_000},
            {"key": ["north", "INV-43"], "settled_payment_count": 0, "settled_payment_cents": 0},
            {"key": ["south", "INV-42"], "settled_payment_count": 1, "settled_payment_cents": 1_500},
        ])

    def test_legitimate_split_payments_and_exclusions(self):
        outcome = run_fixture(fixture("B02"))
        report = outcome["invoice_id_only"]["attribution"]
        self.assertEqual(report["verdict"], "complete")
        self.assertEqual(report["effects"], [{"kind": "source_change", "cents": 12_000}])
        self.assertEqual(report["row_diff"], [])
        for version in ("invoice_id_only", "composite_join"):
            result = outcome[version]["dbt_test"]
            self.assertEqual(result["status"], "pass")
            payments = {tuple(row["key"]): (row["settled_payment_count"], row["settled_payment_cents"])
                        for row in result["enriched_payments"]}
            self.assertEqual(payments, {
                ("north", "INV-17"): (1, 4_000), ("north", "INV-42"): (2, 5_000),
                ("north", "INV-43"): (0, 0), ("south", "INV-77"): (1, 1_500),
            })

    def test_duplicate_loaded_invoice_is_not_blame_on_join(self):
        outcome = run_fixture(fixture("B03"))
        report = outcome["invoice_id_only"]["attribution"]
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["first_row_contract_violation"], "main.stg_invoices")
        self.assertEqual(report["effects"], [])
        self.assertEqual(report["residual_cents"], 24_000)
        self.assertIn("source_control_does_not_reconcile_to_staging", report["issues"])
        self.assertEqual(report["row_diff"][0]["reason"], "duplicate_expected_key")
        self.assertEqual(report["attribution"]["primary_code_contribution_cents"], 0)
        from investigation import investigate
        diagnosis, _ = investigate(report, "single")
        self.assertEqual(diagnosis["verdict"], "partial")
        self.assertEqual(diagnosis["accepted_effects"], [])
        self.assertFalse(any(f["status"] == "supported" for f in diagnosis["findings"]))
        for version in ("invoice_id_only", "composite_join"):
            result = outcome[version]["dbt_test"]
            self.assertEqual(result["status"], "fail")
            self.assertEqual(result["failures"], [
                {"key": ["north", "INV-42"], "expected_rows": 2, "observed_rows": 2,
                 "delta_cents": 0, "reason": "upstream_duplicate_in_staging"},
            ])

    def test_same_ast_guard_accepts_only_the_declared_composite_join(self):
        spec = ProjectSpec.load(SPEC.read_bytes())
        refs = {value.split(".")[1]: relation(value) for value in spec.model_inputs}
        old = select_sql(BROKEN.read_bytes(), refs)
        fixed = select_sql(CORRECT.read_bytes(), refs)
        options = {"original_sql": old, "allowed_join_columns": spec.business_key}
        self.assertTrue(verify_patch_is_join_only(patched_sql=fixed, **options)[0])
        self.assertFalse(verify_patch_is_join_only(patched_sql=fixed + " WHERE TRUE", **options)[0])

    def test_new_payment_after_alert_is_rejected(self):
        late = fixture("B01")
        late["payments"][0][-1] = "2026-12-13T10:00:00Z"
        with self.assertRaisesRegex(ContractError, "alert cutoff: raw.payments"):
            exercise_version(late, BROKEN, attribute=True)
