"""Fixture facts and their expected attribution are derived by hand."""
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

import duckdb

from artifacts import lock_entries
from contract_attribution import analyze
from contracts import ContractError, ProjectSpec
from row_diff import row_diff
from shop_replay import CASE, ROOT

WORKFLOW = ROOT / "phase1"
SPEC = WORKFLOW / "projects/shop.json"
KPI = ROOT / "dbt_project/models/fct_daily_revenue.sql"
BASE, CURRENT = date(2026, 11, 23), date(2026, 11, 30)
HISTORICAL = "historical_published"
REPUBLISHED = "republished_new_sql"


class ContractAttribution(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.case = Path(scratch.name) / "case"
        shutil.copytree(CASE, self.case)
        self.alert_file = self.case / "case.json"
        self.snapshot = self.case / "snapshot.duckdb"

    def lock(self, mode=HISTORICAL):
        return {"schema_version": 1, "publication_mode": mode, "inputs": lock_entries(self.case, SPEC, KPI)}

    def run_analysis(self, mode=HISTORICAL):
        return analyze(self.case, SPEC, KPI, self.lock(mode))

    def publish(self, baseline, current):
        info = json.loads(self.alert_file.read_text(encoding="utf-8"))
        info["alert"].update(baseline_cents=baseline, observed_cents=current, delta_cents=current - baseline)
        self.alert_file.write_text(json.dumps(info), encoding="utf-8")

    def build_small_case(self, *, fanout, zero):
        # Manually specified source. In the interaction case the two y orders
        # are each counted a second time by the new JOIN (20 in B and 10 in C).
        amounts = (0, 0, 0, 0) if zero else (80, 20, 80, 10)
        before = ROOT / "demo/case_004/sql/before/int_orders_with_store.sql"
        after = ROOT / "demo/case_004/sql/after/int_orders_with_store.sql"
        self.assertIn("o.store_id = s.store_id", before.read_text())
        self.assertIn("o.store_code = s.store_code", after.read_text())
        with duckdb.connect(str(self.snapshot)) as db:
            db.execute("delete from main.stg_orders")
            db.executemany(
                """insert into main.stg_orders (order_id, store_id, store_code, business_date, net_cents)
                   values (?, ?, ?, ?, ?)""",
                [(f"fixture{i}", i % 2 + 1, ("x", "y")[i % 2], BASE if i < 2 else CURRENT, amount)
                 for i, amount in enumerate(amounts)],
            )
            db.execute("delete from main.stg_stores")
            db.execute("insert into main.stg_stores (store_id,store_code) values (1,'x'),(2,'y')")
            if fanout:
                db.execute("insert into main.stg_stores (store_id,store_code) values (3,'y')")
            db.execute("create or replace table main.int_orders_with_store as select o.order_id, o.business_date, "
                       "o.net_cents, s.store_id, s.store_code, s.region from main.stg_orders o "
                       "join main.stg_stores s on o.store_code = s.store_code")
            # Populate expected publication and source values independently of the analyzer.
            db.execute("delete from main.fct_daily_revenue")
            db.execute("delete from source_control.daily_totals")
            db.executemany("insert into main.fct_daily_revenue values (?,?)",
                           [(BASE, 120 if fanout else 0), (CURRENT, 100 if fanout else 0)])
            db.executemany(
                """insert into source_control.daily_totals
                   (business_date, net_revenue_cents, order_count, recorded_at)
                   values (?, ?, 2, TIMESTAMPTZ '2026-12-01 04:00:00+00')""",
                [(BASE, 100 if fanout else 0), (CURRENT, 90 if fanout else 0)],
            )

    def test_checked_in_case_and_original_lock(self):
        original = json.loads((WORKFLOW / "projects/case_004.lock.json").read_text())
        report = analyze(self.case, SPEC, KPI, original)
        self.assertEqual(report["verdict"], "complete")
        self.assertEqual(report["observed_delta_cents"], -1_800_000)
        self.assertEqual(report["residual_cents"], 0)
        self.assertTrue(report["artifact_generated_after_alert"])
        self.assertEqual(report["affected_keys_count"], 60)
        self.assertEqual(report["effects"], [
            {"kind": "pipeline_version_effect", "cents": -1_100_000},
            {"kind": "source_change", "cents": -700_000},
        ])

    def test_historical_and_republished_with_nonzero_interaction(self):
        self.build_small_case(fanout=True, zero=False)
        self.publish(100, 100)
        historical = self.run_analysis()
        self.publish(120, 100)
        republished = self.run_analysis(REPUBLISHED)
        for report, delta, code in ((historical, 0, 10), (republished, -20, -10)):
            with self.subTest(mode=report["publication_mode"]):
                self.assertEqual(report["verdict"], "complete")
                self.assertEqual(report["observed_delta_cents"], delta)
                self.assertEqual(report["residual_cents"], 0)
                self.assertEqual(report["matrix_cents"], dict(zip(
                    ("old_on_baseline_cents", "new_on_baseline_cents", "old_on_current_cents", "new_on_current_cents"),
                    (100, 120, 90, 100), strict=True,
                )))
                result = report["attribution"]
                self.assertEqual(result["code_effect_on_baseline_cents"], 20)
                self.assertEqual(result["interaction_cents"], -10)
                self.assertEqual(report["effects"], [
                    {"kind": "pipeline_version_effect", "cents": code},
                    {"kind": "source_change", "cents": -10},
                ])
                self.assertEqual({row["reason"] for row in report["row_diff"]}, {"fanout"})
                self.assertEqual(report["affected_keys_count"], 2)

    def test_missing_late_or_inconsistent_source_never_becomes_a_claim(self):
        for mutation, reason in (
            ("update source_control.daily_totals set order_count=0", "source_control_does_not_reconcile_to_staging"),
            ("update source_control.daily_totals set recorded_at = '2026-12-01T05:01:00Z'::timestamptz",
             "source_control_missing_or_ambiguous_at_cutoff"),
            ("drop table source_control.daily_totals", "source_control_unavailable"),
        ):
            with self.subTest(reason=reason):
                with duckdb.connect(str(self.snapshot)) as db:
                    db.execute(mutation)
                report = self.run_analysis()
                self.assertEqual(report["verdict"], "partial")
                self.assertIn(reason, report["issues"])
                self.assertIsNone(report["source_control_cents"])
                self.assertEqual(report["residual_cents"], -700_000)
                self.assertEqual(report["effects"], [{"kind": "pipeline_version_effect", "cents": -1_100_000}])

    def test_valid_zero_and_absent_period_are_distinct(self):
        self.build_small_case(fanout=False, zero=True)
        self.publish(0, 0)
        valid = self.run_analysis()
        self.assertEqual(valid["verdict"], "complete")
        self.assertEqual(valid["source_control_cents"], (0, 0))
        self.assertEqual(valid["effects"], [])
        self.assertEqual(valid["residual_cents"], 0)
        with duckdb.connect(str(self.snapshot)) as db:
            db.execute("delete from main.stg_orders where business_date = ?", [BASE])
        absent = self.run_analysis()
        self.assertEqual((absent["verdict"], absent["reason"]), ("abstained", "missing_kpi_period"))
        self.assertIsNone(absent["matrix_cents"]["old_on_baseline_cents"])

    def test_snapshot_and_other_inputs_are_bound_to_lock(self):
        old_lock = self.lock()
        with duckdb.connect(str(self.snapshot)) as db:
            db.execute("create table marker as select 'a different snapshot' as tag")
        with self.assertRaisesRegex(ContractError, "hash mismatch: snapshot"):
            analyze(self.case, SPEC, KPI, old_lock)
        # Source files were not written by the verifier.
        path = self.case / "sql" / "before" / "int_orders_with_store.sql"
        path.write_text(path.read_text() + "\n-- changed", encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "hash mismatch: before_sql"):
            analyze(self.case, SPEC, KPI, old_lock)

    def test_lock_is_portable_between_lf_and_crlf_checkouts(self):
        lock = self.lock()
        for path in (*self.case.rglob("*.json"), *self.case.rglob("*.sql")):
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self.run_analysis(), analyze(self.case, SPEC, KPI, lock))

    def test_equal_delta_with_wrong_levels_abstains(self):
        self.publish(10_000_100, 8_200_100)
        result = self.run_analysis()
        self.assertEqual((result["verdict"], result["reason"]), ("abstained", "replay_alert_mismatch"))
        self.assertEqual(result["effects"], [])

    def test_rejects_late_snapshot_rows_and_mismatched_artifacts(self):
        with duckdb.connect(str(self.snapshot)) as db:
            db.execute("update raw.orders set _loaded_at = timestamptz '2026-12-01 06:00:00+00'")
        with self.assertRaisesRegex(ContractError, "alert cutoff"):
            self.run_analysis()
        run_file = self.case / "artifacts/run_results.json"
        run = json.loads(run_file.read_text())
        run["metadata"]["invocation_id"] = "unrelated-invocation"
        run_file.write_text(json.dumps(run))
        with self.assertRaisesRegex(ContractError, "artifacts do not belong"):
            self.run_analysis()

    def test_period_validations_are_independent_of_lock(self):
        info = json.loads(self.alert_file.read_text(encoding="utf-8"))
        info["alert"]["baseline_period"] = info["alert"]["current_period"]
        self.alert_file.write_text(json.dumps(info), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "period ordering"):
            self.run_analysis()

    def test_composite_key_and_date_shift_in_the_same_diff(self):
        expected = [("origin-a", "shared", BASE, 100), ("origin-b", "shared", CURRENT, 100)]
        observed = [("origin-a", "shared", CURRENT, 100), ("origin-b", "shared", CURRENT, 100)]
        changes = list(row_diff(expected, observed, (BASE, CURRENT)))
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].key, ("origin-a", "shared"))
        self.assertEqual(changes[0].reason, "business_date_shifted_or_null")
        self.assertEqual((changes[0].baseline_delta_cents, changes[0].current_delta_cents), (-100, 100))

    def test_invalid_key_or_free_form_eligibility_filter(self):
        config = json.loads(SPEC.read_text())
        config["business_key"] = ["order_id", "order_id"]
        with self.assertRaises(ContractError):
            ProjectSpec.load(json.dumps(config).encode())
        config["business_key"] = ["order_id"]
        config["eligible_rows"] = "1 = 1"
        with self.assertRaises(ContractError):
            ProjectSpec.load(json.dumps(config).encode())
