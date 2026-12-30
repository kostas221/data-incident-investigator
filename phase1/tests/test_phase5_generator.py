"""Phase 05 verification: contract-driven singular SQL + minimal dbt unit_tests.yml."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from contracts import ProjectSpec
from test_generator import (
    HERE,
    _preset_config,
    build_minimal_unit_test_bundle,
    export_bundle,
    generate_singular_test_sql,
    verify_bundle_in_dbt,
)


class Phase5TestGenerator(unittest.TestCase):
    def test_singular_sql_contains_no_memorized_incident_values(self):
        shop_spec = ProjectSpec.load((HERE / "projects/shop.json").read_bytes())
        inv_spec = ProjectSpec.load((HERE / "projects/invoices/project.json").read_bytes())

        shop_sql = generate_singular_test_sql(shop_spec)
        inv_sql = generate_singular_test_sql(inv_spec)

        for forbidden in ("2026-11-23", "2026-11-30", "1100000", "o0000", "INV-42", "2026-12-12", "19500"):
            self.assertNotIn(forbidden, shop_sql)
            self.assertNotIn(forbidden, inv_sql)

        self.assertIn("is not distinct from", shop_sql)
        self.assertIn("is not distinct from", inv_sql)
        self.assertIn("ref('stg_orders')", shop_sql)
        self.assertIn("ref('stg_invoices')", inv_sql)
        self.assertIn("source_relation", inv_sql)
        self.assertIn("invoice_id", inv_sql)

    def test_shop_case_004_bundle_red_green_mutations_and_export(self):
        with tempfile.TemporaryDirectory(prefix="dii_t5_shop_") as td:
            tmp = Path(td)
            spec, dbt_dir, snap, broken, fixed, test_name = _preset_config("shop", tmp, None)
            bundle = build_minimal_unit_test_bundle(
                spec,
                snap,
                broken_model_sql_path=broken,
                fixed_model_sql_path=fixed,
                test_name=test_name,
            )
            self.assertEqual(bundle["witness_row_count"], 2)
            self.assertEqual(bundle["full_snapshot_failure_count"], 60)
            self.assertIn("anon_region_", bundle["unit_test_yaml"])
            self.assertIn("format: dict", bundle["unit_test_yaml"])

            ver = verify_bundle_in_dbt(
                bundle,
                spec,
                dbt_project_dir=dbt_dir,
                snapshot_path=snap,
                broken_model_sql_path=broken,
                fixed_model_sql_path=fixed,
            )
            self.assertEqual(ver["red"]["singular"]["status"], "fail")
            self.assertEqual(ver["red"]["singular"]["failures"], 60)
            self.assertEqual(ver["red"]["unit"]["status"], "fail")
            self.assertEqual(ver["green"]["singular"]["status"], "pass")
            self.assertEqual(ver["green"]["unit"]["status"], "pass")
            self.assertEqual(ver["mutations"]["zero_sum_plus_minus_one_cent"]["failures"], 2)
            self.assertEqual(ver["mutations"]["zero_sum_plus_minus_one_cent"]["delta_cents"], 0)
            self.assertEqual(ver["mutations"]["null_period_single_row"]["failures"], 1)

            exported = export_bundle(bundle, tmp / "out")
            self.assertTrue(Path(exported["singular_sql_path"]).is_file())
            self.assertTrue(Path(exported["unit_test_yaml_path"]).is_file())
            self.assertTrue(Path(exported["report_path"]).is_file())

    def test_invoices_b01_minimal_3_row_unit_test_reproduces_collision(self):
        with tempfile.TemporaryDirectory(prefix="dii_t5_inv_") as td:
            tmp = Path(td)
            spec, dbt_dir, snap, broken, fixed, test_name = _preset_config("invoices-b01", tmp, None)
            bundle = build_minimal_unit_test_bundle(
                spec,
                snap,
                broken_model_sql_path=broken,
                fixed_model_sql_path=fixed,
                test_name=test_name,
            )
            # 1 passing control row + 2 colliding INV-42 rows across two sources = 3 rows!
            self.assertEqual(bundle["witness_row_count"], 3)
            self.assertEqual(bundle["witness_failure_reasons"], ["fanout_duplicate_after_join"])

            ver = verify_bundle_in_dbt(
                bundle,
                spec,
                dbt_project_dir=dbt_dir,
                snapshot_path=snap,
                broken_model_sql_path=broken,
                fixed_model_sql_path=fixed,
            )
            self.assertEqual(ver["red"]["singular"]["status"], "fail")
            self.assertEqual(ver["red"]["singular"]["failures"], 2)
            self.assertEqual(ver["red"]["unit"]["status"], "fail")
            self.assertEqual(ver["green"]["singular"]["status"], "pass")
            self.assertEqual(ver["green"]["unit"]["status"], "pass")
            self.assertEqual(ver["mutations"]["zero_sum_plus_minus_one_cent"]["failures"], 2)
            self.assertEqual(ver["mutations"]["null_period_single_row"]["failures"], 1)

    def test_fresh_seeds_reproduce_and_pass_for_both_projects(self):
        with tempfile.TemporaryDirectory(prefix="dii_t5_seed_") as td:
            tmp = Path(td)
            for preset, seed in (("shop", 20261230), ("invoices-b01", 20261231)):
                spec, dbt_dir, snap, broken, fixed, test_name = _preset_config(preset, tmp, seed)
                bundle = build_minimal_unit_test_bundle(
                    spec,
                    snap,
                    broken_model_sql_path=broken,
                    fixed_model_sql_path=fixed,
                    test_name=test_name,
                )
                ver = verify_bundle_in_dbt(
                    bundle,
                    spec,
                    dbt_project_dir=dbt_dir,
                    snapshot_path=snap,
                    broken_model_sql_path=broken,
                    fixed_model_sql_path=fixed,
                )
                self.assertEqual(ver["red"]["singular"]["status"], "fail", preset)
                self.assertEqual(ver["red"]["unit"]["status"], "fail", preset)
                self.assertEqual(ver["green"]["singular"]["status"], "pass", preset)
                self.assertEqual(ver["green"]["unit"]["status"], "pass", preset)
                self.assertEqual(ver["mutations"]["zero_sum_plus_minus_one_cent"]["delta_cents"], 0, preset)
                self.assertEqual(ver["mutations"]["null_period_single_row"]["failures"], 1, preset)


if __name__ == "__main__":
    unittest.main()
