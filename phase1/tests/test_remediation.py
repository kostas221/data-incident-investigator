"""Phase 08 acceptance tests using both registered projects and native dbt."""
import tempfile
import unittest
from pathlib import Path

import duckdb

from contracts import ContractError, relation
from dii_v1_1_kit import verify_patch_is_join_only
from dii_v1_1_kit.dbt_sandbox import run_dbt
from investigation import investigate
from remediation import (
    fingerprint,
    logical_snapshot,
    prepare,
    propose,
    remediate,
    stage,
    transform,
)


class RemediationTest(unittest.TestCase):
    def test_logical_snapshot_detects_changed_values_even_when_totals_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project, _ = stage("invoices-b01", root)
            spec, report, snap = prepare("invoices-b01", root, project)
            with duckdb.connect(str(snap)) as db:
                db.execute("CREATE OR REPLACE TABLE raw.payments AS SELECT * FROM raw.payments ORDER BY payment_id DESC")
            self.assertEqual(logical_snapshot(snap, spec), report["logical_snapshot_sha256"])
            with duckdb.connect(str(snap)) as db:
                db.execute("UPDATE raw.payments SET payment_id='changed' WHERE payment_id='PAY-02'")
            self.assertNotEqual(logical_snapshot(snap, spec), report["logical_snapshot_sha256"])

    def test_native_validation(self):
        for preset, before, after, count in (("shop", 8200000, 9300000, 60), ("invoices-b01", 41500, 22000, 2)):
            with self.subTest(preset=preset):
                result = remediate(preset)
                self.assertEqual(result["validation_state"], "awaiting_human_review")
                checks = result["red_green_results"]["checks"]
                self.assertEqual([(c["cents"], c["status"]) for c in checks],
                                 [(before, "fail"), (after, "pass"), (before, "fail")])
                self.assertEqual(result["predicted_change_cents"], after - before)
                self.assertEqual(len(result["row_diff"]), count)
                self.assertEqual(result["test_hash"], fingerprint(result["tests"]))
                self.assertEqual(result.pop("id"), fingerprint(result))

    def test_ineligible_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project, _ = stage("shop", root)
            spec, report, _ = prepare("shop", root, project)
            run, _ = investigate(report, "rules")
            for changes in ({"verdict": "partial"}, {"residual_cents": 1}, {"conflicts": ["policy"]},
                            {"snapshot_sha256": "changed"}, {"unresolved": ["pipeline"]}):
                self.assertIsNone(propose("shop", spec, report, run | changes))
            source = [e for e in report["effects"] if e["kind"] == "source_change"]
            self.assertIsNone(propose("shop", spec, report | {"effects": source}, run | {"accepted_effects": source}))

    def test_only_exact_join_accepted(self):
        base = "select a.id from orders a join stores b on a.code = b.code"
        good = base.replace(".code", ".id")
        for bad in (good + " where false", good + " group by a.id", good + " having false",
                    good + " limit 1", good.replace("select", "select distinct"),
                    good.replace("a.id from", "b.id from"), good + " and a.id > 0",
                    good.replace("b.id", "b.other"), good + "; select 1"):
            with self.subTest(sql=bad):
                self.assertFalse(verify_patch_is_join_only(original_sql=base, patched_sql=bad,
                                                           allowed_join_columns=["id"])[0])

    def test_reference_policy_drift(self):
        sql = b"select a.id from {{ ref('orders') }} a join {{ ref('stores') }} b\n    on a.code = b.code\n"
        refs = {name: relation("main." + name) for name in ("orders", "stores")}
        with self.assertRaises(ContractError):
            transform(sql, sql, refs, ("id",))

    def test_expired_leg_never_launches(self):
        with self.assertRaises(TimeoutError):
            run_dbt(Path.cwd(), {"DII_LEG_DEADLINE": "0"}, "run")
