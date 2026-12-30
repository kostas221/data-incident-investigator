"""Scenario C01 tests: detect LEFT JOIN silently collapsed into INNER JOIN by a WHERE filter."""
from __future__ import annotations

import unittest

import duckdb

from dii_v1_1_kit import detect_left_join_null_rejection, verify_patch_is_join_only


class ScenarioC01LeftJoinCollapse(unittest.TestCase):
    def test_detects_null_rejecting_where_predicates_and_matches_duckdb_behavior(self):
        broken_sql = """
            SELECT o.order_id, o.net_cents, s.store_status
            FROM orders AS o
            LEFT JOIN stores AS s
                ON o.store_id = s.store_id
            WHERE s.store_status = 'active'
        """
        inner_sql = """
            SELECT o.order_id, o.net_cents, s.store_status
            FROM orders AS o
            INNER JOIN stores AS s
                ON o.store_id = s.store_id
            WHERE s.store_status = 'active'
        """
        findings = detect_left_join_null_rejection(broken_sql)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].right_table, "stores")
        self.assertEqual(findings[0].alias, "s")
        self.assertEqual(findings[0].mechanism, "left_join_collapsed_by_where")

        # Verify in real DuckDB 2.0 that the WHERE filter truly collapses LEFT JOIN -> INNER JOIN.
        with duckdb.connect(":memory:") as db:
            db.execute("CREATE TABLE orders (order_id VARCHAR, store_id VARCHAR, net_cents BIGINT)")
            db.execute("CREATE TABLE stores (store_id VARCHAR, store_status VARCHAR)")
            db.executemany("INSERT INTO orders VALUES (?,?,?)", [
                ("o1", "s1", 1000),
                ("o2", "s_missing", 2000),
                ("o3", "s_inactive", 3000),
            ])
            db.executemany("INSERT INTO stores VALUES (?,?)", [
                ("s1", "active"),
                ("s_inactive", "inactive"),
            ])
            left_rows = db.execute(broken_sql).fetchall()
            inner_rows = db.execute(inner_sql).fetchall()
            self.assertEqual(left_rows, inner_rows)
            self.assertEqual(len(left_rows), 1)

    def test_catches_common_null_rejecting_operators(self):
        predicates = [
            "s.status = 'active'",
            "s.status != 'closed'",
            "s.tier > 2",
            "s.region IN ('EU', 'US')",
            "s.name LIKE 'Ath%'",
            "s.score BETWEEN 10 AND 20",
            "s.store_id IS NOT NULL",
            "o.net_cents > 0 AND s.status = 'active'",
        ]
        for pred in predicates:
            with self.subTest(predicate=pred):
                sql = f"SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE {pred}"
                findings = detect_left_join_null_rejection(sql)
                self.assertEqual(len(findings), 1, pred)

    def test_safe_left_join_patterns_have_zero_false_positives(self):
        safe_queries = [
            # Filter placed inside ON clause instead of WHERE
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id AND s.status = 'active'",
            # Anti-join checking IS NULL
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE s.store_id IS NULL",
            # Explicit NULL preservation with OR
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE (s.status = 'active' OR s.status IS NULL)",
            # Filter strictly on left table
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE o.status = 'completed'",
            # Intentional INNER JOIN
            "SELECT o.id FROM orders o INNER JOIN stores s ON o.store_id = s.store_id WHERE s.status = 'active'",
            # COALESCE wrapping right column
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE COALESCE(s.status, 'active') = 'active'",
        ]
        for sql in safe_queries:
            with self.subTest(sql=sql):
                self.assertEqual(detect_left_join_null_rejection(sql), [])

    def test_blocks_join_key_patch_when_left_join_is_collapsed_by_where(self):
        broken_sql = (
            "SELECT o.order_id, o.net_cents "
            "FROM stg_orders o LEFT JOIN stg_stores s ON o.store_code = s.store_code "
            "WHERE s.region = 'Attica'"
        )
        proposed_key_patch = (
            "SELECT o.order_id, o.net_cents "
            "FROM stg_orders o LEFT JOIN stg_stores s ON o.store_id = s.store_id "
            "WHERE s.region = 'Attica'"
        )
        ok, reason = verify_patch_is_join_only(
            original_sql=broken_sql,
            patched_sql=proposed_key_patch,
            allowed_join_columns=["store_id"],
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "left_join_collapsed_by_where_requires_manual_review")


if __name__ == "__main__":
    unittest.main()
