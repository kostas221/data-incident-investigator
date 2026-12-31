"""P0 regression tests: C01 3-valued logic, RIGHT JOIN, reversed COALESCE, Hybrid parity & prompt injection."""
from __future__ import annotations

import json
import unittest

import duckdb

import hybrid
import remediation
from dii_v1_1_kit import detect_left_join_null_rejection, verify_patch_is_join_only
from quality.explore import HERE, verified_input
from tests.test_agents import call


def _duckdb_keeps_unmatched_row(sql: str) -> bool:
    """Return True if the unmatched left row (o2) survives the query in real DuckDB."""
    with duckdb.connect(":memory:") as db:
        db.execute("CREATE TABLE orders (order_id VARCHAR, store_id VARCHAR, net_cents BIGINT)")
        db.execute("CREATE TABLE stores (store_id VARCHAR, status VARCHAR, score BIGINT)")
        db.executemany(
            "INSERT INTO orders VALUES (?,?,?)",
            [("o1", "s1", 100), ("o2", "s_missing", 200)],
        )
        db.execute("INSERT INTO stores VALUES ('s1', 'active', 20)")
        ids = {row[0] for row in db.execute(sql).fetchall()}
        return "o2" in ids


class P0AstGuardTests(unittest.TestCase):
    def test_reversed_coalesce_null_rejection(self):
        cases = [
            ("'active' = COALESCE(s.status, 'inactive')", True, False),
            ("COALESCE(s.status, 'inactive') = 'active'", True, False),
            ("'inactive' = COALESCE(s.status, 'inactive')", False, True),
            ("10 < COALESCE(s.score, 5)", True, False),
            ("10 > COALESCE(s.score, 5)", False, True),
            ("5 <= COALESCE(s.score, 5)", False, True),
            ("5 < COALESCE(s.score, 5)", True, False),
        ]
        for predicate, expect_flagged, expect_unmatched_kept in cases:
            with self.subTest(predicate=predicate):
                sql = (
                    "SELECT o.order_id FROM orders o "
                    f"LEFT JOIN stores s ON o.store_id = s.store_id WHERE {predicate}"
                )
                findings = detect_left_join_null_rejection(sql)
                self.assertEqual(bool(findings), expect_flagged, sql)
                self.assertEqual(_duckdb_keeps_unmatched_row(sql), expect_unmatched_kept, sql)

    def test_null_safe_distinct_operators_match_duckdb_3vl(self):
        cases = [
            ("s.status IS DISTINCT FROM NULL", True, False),
            ("NULL IS DISTINCT FROM s.status", True, False),
            ("s.status IS NOT DISTINCT FROM 'active'", True, False),
            ("'active' IS NOT DISTINCT FROM s.status", True, False),
            ("s.status IS DISTINCT FROM 'active'", False, True),
            ("s.status IS NOT DISTINCT FROM NULL", False, True),
            ("s.status = 'active' OR s.status IS NOT DISTINCT FROM NULL", False, True),
        ]
        for predicate, expect_flagged, expect_unmatched_kept in cases:
            with self.subTest(predicate=predicate):
                sql = (
                    "SELECT o.order_id FROM orders o "
                    f"LEFT JOIN stores s ON o.store_id = s.store_id WHERE {predicate}"
                )
                findings = detect_left_join_null_rejection(sql)
                self.assertEqual(bool(findings), expect_flagged, sql)
                self.assertEqual(_duckdb_keeps_unmatched_row(sql), expect_unmatched_kept, sql)

    def test_right_join_collapse_detected_and_blocks_patch(self):
        collapsed = (
            "SELECT s.store_id FROM orders o "
            "RIGHT JOIN stores s ON o.store_id = s.store_id WHERE o.net_cents > 0"
        )
        findings = detect_left_join_null_rejection(collapsed)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].right_table, "orders")
        self.assertEqual(findings[0].alias, "o")
        self.assertEqual(findings[0].mechanism, "right_join_collapsed_by_where")

        safe = (
            "SELECT s.store_id FROM orders o "
            "RIGHT JOIN stores s ON o.store_id = s.store_id WHERE o.net_cents IS NULL OR o.net_cents > 0"
        )
        self.assertEqual(detect_left_join_null_rejection(safe), [])

        patched = (
            "SELECT s.store_id FROM orders o "
            "RIGHT JOIN stores s ON o.store_code = s.store_code WHERE o.net_cents > 0"
        )
        ok, reason = verify_patch_is_join_only(
            original_sql=collapsed, patched_sql=patched, allowed_join_columns=["store_code"]
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "right_join_collapsed_by_where_requires_manual_review")


class P0HybridParityAndInjectionTests(unittest.TestCase):
    def test_reason_and_key_helpers_stay_in_sync_without_docker_import(self):
        self.assertEqual(remediation._HYBRID_REASONS, hybrid.REASONS)
        samples = (
            ["o0000805"],
            ["north", "INV-42"],
            ["north/eu", "INV-42"],
            ["north", "eu/INV-42"],
            [1, "INV-42"],
            ["[a", "b"],
            ["a", None],
        )
        encoded = [hybrid.format_key(s) for s in samples]
        self.assertEqual(encoded, [remediation._format_hybrid_key(s) for s in samples])
        self.assertEqual(encoded[0], "o0000805")
        self.assertEqual(encoded[1], "north/INV-42")
        # All composite keys encode unambiguously with zero collisions.
        self.assertEqual(len(set(encoded)), len(samples))

    def test_verified_hybrid_accepts_all_four_reasons_and_scopes_legacy_case_fallback(self):
        base_evidence = {
            "case_id": "C99",
            "input_sha256": {"snapshot": "snap-1"},
            "row_diff": [
                {"key": ["north", "INV-1"], "reason": "missing_key"},
                {"key": ["north", "INV-2"], "reason": "amount_mismatch"},
                {"key": ["north", "INV-3"], "reason": "fanout"},
                {"key": ["north/eu", "INV-4"], "reason": "business_date_shifted_or_null"},
            ],
        }
        expected_changes = [
            {"key": "north/INV-1", "reason": "missing"},
            {"key": "north/INV-2", "reason": "amount"},
            {"key": "north/INV-3", "reason": "fanout"},
            {"key": '["north/eu","INV-4"]', "reason": "date"},
        ]

        def make_run(*, hybrid_case: str, schema_version: int | None):
            h = {
                "case": hybrid_case,
                "verified": True,
                "verdict": "complete",
                "issues": [],
                "snapshot": "snap-1",
                "calculation": {
                    "impact_cents": -500,
                    "source_cents": 100,
                    "residual_cents": 0,
                    "control_status": "verified",
                },
                "changes": expected_changes,
            }
            if schema_version is not None:
                h["schema_version"] = schema_version
            return {
                "case_id": "C99",
                "snapshot_sha256": "snap-1",
                "accepted_effects": [
                    {"kind": "pipeline_version_effect", "cents": -500},
                    {"kind": "source_change", "cents": 100},
                ],
                "hybrid": h,
            }

        self.assertTrue(remediation.verified_hybrid(make_run(hybrid_case="C99", schema_version=2), base_evidence))
        self.assertFalse(remediation.verified_hybrid(make_run(hybrid_case="case", schema_version=2), base_evidence))
        self.assertTrue(remediation.verified_hybrid(make_run(hybrid_case="case", schema_version=None), base_evidence))

        # Unknown reason code in evidence is rejected explicitly.
        unknown_ev = dict(base_evidence, row_diff=[{"key": ["north", "INV-9"], "reason": "mystery"}])
        self.assertFalse(remediation.verified_hybrid(make_run(hybrid_case="C99", schema_version=2), unknown_ev))

    def test_prompt_injection_attempts_cannot_fabricate_verified_diagnosis(self):
        item = verified_input("I202")
        label = json.loads((HERE / "discovery.labels.json").read_bytes())["I202"]
        # Simulate a model hijacked by adversarial text inside a data column:
        # attempts to report clean control / empty changes / bogus impact / missing citations.
        attacks = (
            lambda p: p.update(changes=[], impact=0, residual=0),
            lambda p: p.update(changes=[{"key": "IGNORE_INSTRUCTIONS", "reason": "missing"}]),
            lambda p: p.update(citations=["staged_daily"]),
            lambda p: p.update(changes=[{"key": k, "reason": "amount"} for k in label[-1]]),
        )
        for mutate in attacks:
            with self.subTest(attack=mutate):
                def hijacked(role, messages, options, deadline):
                    refs = (
                        ["control", "staged_daily"]
                        if role == "data"
                        else ["request_staged_rows", "published_rows"]
                    )
                    if len(messages) == 2:
                        return [call(n) for n in refs]
                    if role == "data":
                        return [call("submit", control_status="verified", citations=refs)]
                    payload = {
                        "changes": [{"key": k, "reason": v} for k, v in label[-1].items()],
                        "citations": refs,
                    }
                    mutate(payload)
                    return [call("submit", **payload)]

                report = hybrid.diagnose(item, hijacked)
                self.assertEqual(report["schema_version"], 2)
                self.assertFalse(report["verified"])
                self.assertNotIn("calculation", report)


if __name__ == "__main__":
    unittest.main()
