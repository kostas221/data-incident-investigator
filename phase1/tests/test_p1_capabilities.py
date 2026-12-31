"""P1 capability tests: SQLGlot lineage & multi-join AST patcher, checksum bisection,
AST mutation-score engine, and summarized causal explanations / Qr-Hints.
"""
from __future__ import annotations

import unittest

import duckdb

from dii_v1_1_kit import (
    build_qr_hints,
    checksum_bisect_diff,
    detect_left_join_null_rejection,
    evaluate_mutants_in_duckdb,
    extract_column_lineage_map,
    generate_sql_mutants,
    patch_join_on_ast,
    summarize_failing_slice,
    verify_join_patch_with_lineage,
)


class P1AstLineageAndPatcherTests(unittest.TestCase):
    def test_verify_join_patch_supports_cte_multijoin_and_fk_pk_pairs(self):
        schema = {
            "stg_orders": {"order_id": "VARCHAR", "customer_fk": "INT", "store_id": "INT", "net_cents": "BIGINT"},
            "stg_customers": {"id": "INT", "code": "VARCHAR", "segment": "VARCHAR"},
            "stg_stores": {"store_id": "INT", "region": "VARCHAR"},
        }
        original = """
            WITH base_orders AS (
                SELECT order_id, customer_fk, store_id, net_cents
                FROM stg_orders
            )
            SELECT
                o.order_id,
                o.net_cents,
                c.segment,
                s.region
            FROM base_orders AS o
            INNER JOIN stg_customers AS c
                ON o.customer_fk = c.id
            LEFT JOIN stg_stores AS s
                ON o.store_id = s.store_id
        """
        # Change only the customer join from code=code (broken) -> customer_fk=id (FK!=PK).
        broken = original.replace("ON o.customer_fk = c.id", "ON o.order_id = c.code")
        ok, reason = verify_join_patch_with_lineage(
            original_sql=broken,
            patched_sql=original,
            key_pairs=[("customer_fk", "id")],
            target_alias="c",
            schema=schema,
        )
        self.assertTrue(ok, reason)
        self.assertEqual(reason, "ok_ast_and_lineage_verified")

        # Lineage map resolves through the CTE back to leaf tables.
        lin = extract_column_lineage_map(original, schema=schema)
        self.assertEqual(lin["net_cents"], ["stg_orders.net_cents"])
        self.assertEqual(lin["segment"], ["stg_customers.segment"])
        self.assertEqual(lin["region"], ["stg_stores.region"])

        # Targeting wrong join alias is rejected.
        ok, reason = verify_join_patch_with_lineage(
            original_sql=broken,
            patched_sql=original,
            key_pairs=[("customer_fk", "id")],
            target_alias="s",
            schema=schema,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "wrong_target_join")

        # Re-routing an output projection (c.segment -> s.region) is blocked.
        rerouted = original.replace("c.segment,", "s.region AS segment,")
        ok, reason = verify_join_patch_with_lineage(
            original_sql=broken,
            patched_sql=rerouted,
            key_pairs=[("customer_fk", "id")],
            target_alias="c",
            schema=schema,
        )
        self.assertFalse(ok)

    def test_patch_join_on_ast_preserves_jinja_comments_and_string_literals(self):
        dbt_sql = (
            "select o.order_id, c.segment, s.region\n"
            "from {{ ref('stg_orders') }} as o\n"
            "inner join {{ ref('stg_customers') }} as c\n"
            "    on o.customer_code = c.code\n"
            "left join {{ ref('stg_stores') }} as s\n"
            "    on o.store_id = s.store_id\n"
            "where o.note != '-- keep literal'\n"
            "-- trailing comment\n"
        )
        # Ambiguous without target_alias when multiple joins exist.
        with self.assertRaises(ValueError):
            patch_join_on_ast(dbt_sql, key_pairs=[("customer_fk", "id")], left_alias="o")

        patched = patch_join_on_ast(
            dbt_sql,
            key_pairs=[("customer_fk", "id")],
            left_alias="o",
            target_alias="c",
        )
        self.assertIn("{{ ref('stg_orders') }}", patched)
        self.assertIn("{{ ref('stg_customers') }}", patched)
        self.assertIn("{{ ref('stg_stores') }}", patched)
        self.assertIn("on o.customer_fk = c.id", patched)
        self.assertIn("on o.store_id = s.store_id", patched)
        self.assertIn("where o.note != '-- keep literal'", patched)
        self.assertIn("-- trailing comment", patched)


class P1ChecksumBisectionTests(unittest.TestCase):
    def test_bisection_prunes_identical_tables_and_finds_sparse_bugs(self):
        with duckdb.connect(":memory:") as db:
            db.execute("""
                CREATE TABLE expected AS
                SELECT
                    'o' || lpad(cast(i AS VARCHAR), 5, '0') AS order_id,
                    DATE '2026-11-30' AS business_date,
                    (1000 + (i % 97))::BIGINT AS net_cents
                FROM range(2000) AS t(i)
            """)
            db.execute("CREATE TABLE observed AS SELECT * FROM expected")

            # Identical: 1 round, 0 rows fetched.
            clean = checksum_bisect_diff(
                db,
                expected_relation="expected",
                observed_relation="observed",
                business_key=["order_id"],
                period_column="business_date",
                amount_column="net_cents",
            )
            self.assertEqual(clean.diff_rows, [])
            self.assertEqual(clean.rounds, 1)
            self.assertEqual(clean.leaf_rows_fetched, 0)
            self.assertEqual(clean.rows_scanned_total, 4000)

            # Inject 5 sparse defects including zero-sum +/-1 cent and fanout.
            db.execute("DELETE FROM observed WHERE order_id = 'o00010'")
            db.execute("INSERT INTO observed SELECT * FROM expected WHERE order_id = 'o00100'")
            db.execute("UPDATE observed SET business_date = NULL WHERE order_id = 'o00500'")
            db.execute("UPDATE observed SET net_cents = net_cents + 1 WHERE order_id = 'o01000'")
            db.execute("UPDATE observed SET net_cents = net_cents - 1 WHERE order_id = 'o01001'")

            res = checksum_bisect_diff(
                db,
                expected_relation="expected",
                observed_relation="observed",
                business_key=["order_id"],
                period_column="business_date",
                amount_column="net_cents",
                fanout=8,
                max_depth=6,
            )
            by_key = {tuple(d["key"]): d["reason"] for d in res.diff_rows}
            self.assertEqual(
                by_key,
                {
                    ("o00010",): "missing_key",
                    ("o00100",): "fanout",
                    ("o00500",): "business_date_shifted_or_null",
                    ("o01000",): "amount_mismatch",
                    ("o01001",): "amount_mismatch",
                },
            )
            self.assertGreater(res.buckets_pruned, 0)
            # Only a tiny fraction of the 4,000 total rows should be transferred to Python.
            self.assertLess(res.leaf_rows_fetched, 200)

    def test_bisection_handles_composite_keys(self):
        with duckdb.connect(":memory:") as db:
            db.execute("CREATE TABLE exp (src VARCHAR, inv VARCHAR, dt DATE, cents BIGINT)")
            db.execute("CREATE TABLE obs (src VARCHAR, inv VARCHAR, dt DATE, cents BIGINT)")
            db.executemany(
                "INSERT INTO exp VALUES (?,?,?,?)",
                [("north", "INV-42", "2026-12-12", 12000), ("south", "INV-42", "2026-12-12", 7500)],
            )
            db.executemany(
                "INSERT INTO obs VALUES (?,?,?,?)",
                [
                    ("north", "INV-42", "2026-12-12", 12000),
                    ("north", "INV-42", "2026-12-12", 12000),
                    ("south", "INV-42", "2026-12-12", 7500),
                ],
            )
            res = checksum_bisect_diff(
                db,
                expected_relation="exp",
                observed_relation="obs",
                business_key=["src", "inv"],
                period_column="dt",
                amount_column="cents",
            )
            self.assertEqual([(d["key"], d["reason"]) for d in res.diff_rows], [(["north", "INV-42"], "fanout")])


class P1MutationEngineTests(unittest.TestCase):
    def test_mutants_distinguish_weak_vs_guided_witness_fixture(self):
        golden_sql = """
            SELECT DISTINCT
                i.source_relation,
                i.invoice_id,
                i.invoice_date,
                i.invoice_cents + COALESCE(p.settled_cents, 0) AS total_cents
            FROM invoices AS i
            LEFT JOIN payments AS p
                ON i.source_relation = p.source_relation
               AND i.invoice_id = p.invoice_id
            WHERE i.invoice_cents > 0
        """
        mutants = generate_sql_mutants(
            golden_sql,
            amount_column="total_cents",
            period_column="invoice_date",
        )
        ops = {m.operator for m in mutants}
        self.assertTrue(
            {
                "drop_composite_join_term",
                "flip_join_left_to_inner",
                "drop_distinct",
                "flip_comparison_boundary",
                "coalesce_drop_fallback",
                "inject_null_rejecting_where",
                "amount_off_by_one",
                "period_null_drop",
            }
            <= ops,
            ops,
        )

        # Weak fixture: 1 matched invoice only (misses unmatched, duplicate, colliding IDs, boundary 0).
        def weak_setup(db):
            db.execute("CREATE TABLE invoices (source_relation VARCHAR, invoice_id VARCHAR, invoice_date DATE, invoice_cents BIGINT)")
            db.execute("CREATE TABLE payments (source_relation VARCHAR, invoice_id VARCHAR, settled_cents BIGINT)")
            db.execute("INSERT INTO invoices VALUES ('north', 'INV-1', '2026-12-01', 1000)")
            db.execute("INSERT INTO payments VALUES ('north', 'INV-1', 200)")

        # Guided fixture: covers duplicate row, colliding cross-source IDs, unmatched invoice (NULL), and 0-boundary.
        def guided_setup(db):
            weak_setup(db)
            db.executemany(
                "INSERT INTO invoices VALUES (?,?,?,?)",
                [
                    ("north", "INV-1", "2026-12-01", 1000),  # duplicate for DISTINCT
                    ("north", "INV-42", "2026-12-12", 1200),  # colliding ID across sources
                    ("south", "INV-42", "2026-12-12", 750),
                    ("south", "INV-99", "2026-12-15", 500),   # unmatched left row
                    ("south", "INV-0", "2026-12-15", 0),      # > 0 vs >= 0 boundary
                ],
            )
            db.executemany(
                "INSERT INTO payments VALUES (?,?,?)",
                [
                    ("north", "INV-42", 300),
                    ("south", "INV-42", 100),
                ],
            )

        weak_report = evaluate_mutants_in_duckdb(golden_sql=golden_sql, mutants=mutants, setup_fn=weak_setup)
        guided_report = evaluate_mutants_in_duckdb(golden_sql=golden_sql, mutants=mutants, setup_fn=guided_setup)

        self.assertLess(weak_report.mutation_score, 1.0)
        self.assertEqual(guided_report.mutation_score, 1.0, guided_report.outcomes)
        self.assertGreater(guided_report.killed, weak_report.killed)


class P1CausalSummaryTests(unittest.TestCase):
    def test_summarizes_failing_slice_and_builds_qr_hints(self):
        rows = [
            {"order_id": f"ok-{i}", "store_code": f"GR-0{i % 9}", "region": "North", "net_cents": 1000}
            for i in range(80)
        ] + [
            {"order_id": f"bad-{i}", "store_code": f"GR-1{i % 9}", "region": "Attica", "net_cents": 1000}
            for i in range(20)
        ]
        failing_keys = [(f"bad-{i}",) for i in range(20)]
        summary = summarize_failing_slice(
            rows,
            business_key=["order_id"],
            failing_keys=failing_keys,
            excluded_columns=["net_cents"],
        )
        self.assertEqual(summary.total_rows, 100)
        self.assertEqual(summary.failing_rows, 20)
        self.assertTrue(summary.predicates)
        top = summary.predicates[0]
        self.assertEqual((top.column, top.operator, top.value), ("region", "=", "Attica"))
        self.assertEqual((top.precision, top.recall, top.f1), (1.0, 1.0, 1.0))
        self.assertTrue(
            any(p.column == "store_code" and p.operator == "LIKE" and p.value == "GR-1%" for p in summary.predicates)
        )

        collapse = detect_left_join_null_rejection(
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id WHERE s.region = 'Attica'"
        )
        hints = build_qr_hints(
            reason_counts={"upstream_duplicate_in_expected": 2, "fanout": 1},
            collapse_findings=collapse,
            causal_predicates=summary.predicates,
        )
        codes = {h.code for h in hints}
        self.assertEqual(codes, {"move_outer_filter_to_on", "deduplicate_upstream_source", "enforce_composite_join_key"})
        dedup_hint = next(h for h in hints if h.code == "deduplicate_upstream_source")
        self.assertIn("Do NOT patch the downstream JOIN", dedup_hint.action)
        self.assertIn("region = 'Attica'", dedup_hint.evidence)


if __name__ == "__main__":
    unittest.main()
