"""End-to-end verification suite for DII Plan & Reference Kit v1.1 (30/12/2026)."""

from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from dii_v1_1_kit import (
    AttributionMode,
    BudgetExceededError,
    CounterfactualMatrix,
    EffectClaim,
    EvidenceRecord,
    FindingRecord,
    GenAISpanRecorder,
    HandoffPacket,
    ModelPricing,
    ReservationLedger,
    TokenReservationRequest,
    TurnVisibilityGuard,
    build_duckdb_2_hardening_sql,
    compute_counterfactual_attribution,
    extract_joins,
    generate_dbt_unit_test_yaml,
    isolated_dbt_env,
    merge_worker_findings,
    minimize_witness_rows,
    verify_incident_claims,
    verify_patch_is_join_only,
)
from dii_v1_1_kit.attribution import ReplayProof

ROOT = Path(__file__).resolve().parents[1]


def _render_sql_for_sqlite(sql_path: Path) -> str:
    raw = sql_path.read_text(encoding="utf-8")
    # Strip SQL line comments before rendering
    lines = [ln for ln in raw.splitlines() if not ln.strip().startswith("--")]
    sql = "\n".join(lines).strip().rstrip(";")
    sql = re.sub(r"\{\{\s*ref\(\s*['\"]([a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}", r"\1", sql)
    # SQLite 3.39+ uses `IS` / `IS NOT` instead of ANSI `IS NOT DISTINCT FROM` / `IS DISTINCT FROM`
    sql = re.sub(r"\bis\s+distinct\s+from\b", "IS NOT", sql, flags=re.IGNORECASE)
    return sql


class TestSQLDataContracts(unittest.TestCase):
    def test_shop_sql_contract_case_004_and_mutations(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE stg_stores (store_id TEXT, store_code TEXT, store_name TEXT)"
        )
        conn.execute("INSERT INTO stg_stores VALUES ('s_active', 'CODE_OK', 'Athens Flagship')")
        conn.execute("INSERT INTO stg_stores VALUES ('s_unmatched', 'CODE_OLD', 'Thessaloniki Hub')")

        conn.execute(
            "CREATE TABLE stg_orders (order_id TEXT, business_date TEXT, store_id TEXT, store_code TEXT, net_cents INTEGER)"
        )
        # 2026-11-23: 400 orders totaling 10,000,000 cents (100,000 EUR), all matching CODE_OK
        for i in range(1, 401):
            conn.execute(
                "INSERT INTO stg_orders VALUES (?, '2026-11-23', 's_active', 'CODE_OK', 25000)",
                (f"b{i:07d}",),
            )
        # 2026-11-30: 328 matching orders totaling 8,200,000 cents + 60 unmatched store_code orders totaling 1,100,000 cents
        for i in range(1, 329):
            conn.execute(
                "INSERT INTO stg_orders VALUES (?, '2026-11-30', 's_active', 'CODE_OK', 25000)",
                (f"o{i:07d}",),
            )
        # 60 orders totaling exactly 1,100,000 cents (59 * 18333 + 1 * 18353 = 1,100,000)
        for i in range(329, 388):
            conn.execute(
                "INSERT INTO stg_orders VALUES (?, '2026-11-30', 's_unmatched', 'CODE_NEW_POS', 18333)",
                (f"o{i:07d}",),
            )
        conn.execute(
            "INSERT INTO stg_orders VALUES ('o0000388', '2026-11-30', 's_unmatched', 'CODE_NEW_POS', 18353)"
        )

        check_sql = _render_sql_for_sqlite(ROOT.parent / "dbt_project" / "tests" / "assert_store_join_preserves_orders.sql")

        # 1. Broken 'after' join on store_code -> 60 dropped orders, -1,100,000 cents
        conn.execute("DROP TABLE IF EXISTS int_orders_with_store")
        conn.execute(
            """
            CREATE TABLE int_orders_with_store AS
            SELECT o.order_id, o.business_date, o.net_cents, s.store_name
            FROM stg_orders o
            INNER JOIN stg_stores s ON o.store_code = s.store_code
            """
        )
        row = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql})"
        ).fetchone()
        self.assertEqual(row, (60, -1_100_000))

        # 2. Fixed 'before' join on store_id -> 0 failures, 0 delta cents
        conn.execute("DROP TABLE IF EXISTS int_orders_with_store")
        conn.execute(
            """
            CREATE TABLE int_orders_with_store AS
            SELECT o.order_id, o.business_date, o.net_cents, s.store_name
            FROM stg_orders o
            INNER JOIN stg_stores s ON o.store_id = s.store_id
            """
        )
        row_ok = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql})"
        ).fetchone()
        self.assertEqual(row_ok, (0, 0))

        # 3. Zero-sum +/- 1 cent mutation (Scenario A07) -> (2, 0)
        conn.execute(
            """
            UPDATE int_orders_with_store
            SET net_cents = net_cents + CASE WHEN order_id = 'o0000001' THEN 1 ELSE -1 END
            WHERE order_id IN ('o0000001', 'o0000002')
            """
        )
        row_zero_sum = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql})"
        ).fetchone()
        self.assertEqual(row_zero_sum, (2, 0))

        # 4. Date-shift / NULL business_date mutation (Scenario A09, v1.1 fix!) -> (1, 0)
        conn.execute("DROP TABLE IF EXISTS int_orders_with_store")
        conn.execute(
            """
            CREATE TABLE int_orders_with_store AS
            SELECT o.order_id, o.business_date, o.net_cents, s.store_name
            FROM stg_orders o
            INNER JOIN stg_stores s ON o.store_id = s.store_id
            """
        )
        conn.execute(
            "UPDATE int_orders_with_store SET business_date = NULL WHERE order_id = 'o0000001'"
        )
        row_null_date = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0), min(failure_reason) FROM ({check_sql})"
        ).fetchone()
        self.assertEqual(row_null_date, (1, 0, "business_date_shifted_or_null"))
        conn.close()

    def test_invoices_composite_key_contract_b01_and_b02(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE stg_invoices (source_relation TEXT, invoice_id TEXT, invoice_date TEXT, invoice_cents INTEGER)"
        )
        conn.executemany(
            "INSERT INTO stg_invoices VALUES (?, ?, ?, ?)",
            [
                ("quickbooks_eu", "INV-100", "2026-11-30", 50000),
                ("quickbooks_us", "INV-100", "2026-11-30", 80000),
                ("quickbooks_eu", "INV-101", "2026-11-30", 30000),
            ],
        )
        conn.execute(
            "CREATE TABLE stg_payments (source_relation TEXT, invoice_id TEXT, paid_cents INTEGER)"
        )
        # INV-101 has 2 legitimate partial payments in quickbooks_eu (Scenario B02)
        conn.executemany(
            "INSERT INTO stg_payments VALUES (?, ?, ?)",
            [
                ("quickbooks_eu", "INV-100", 50000),
                ("quickbooks_us", "INV-100", 80000),
                ("quickbooks_eu", "INV-101", 10000),
                ("quickbooks_eu", "INV-101", 20000),
            ],
        )

        check_sql = _render_sql_for_sqlite(
            ROOT / "projects/invoices/dbt/tests/assert_invoice_composite_join_preserves_grain.sql"
        )

        # Broken model joining ONLY on invoice_id (Scenario B01) -> fan-out on INV-100!
        conn.execute(
            """
            CREATE TABLE int_invoices_with_payments AS
            WITH pay_by_id_only AS (
                SELECT invoice_id, sum(paid_cents) AS paid_cents
                FROM stg_payments
                GROUP BY invoice_id
            ),
            bad_join AS (
                SELECT i.source_relation, i.invoice_id, i.invoice_date, i.invoice_cents
                FROM stg_invoices i
                LEFT JOIN stg_payments p ON i.invoice_id = p.invoice_id
            )
            SELECT * FROM bad_join
            """
        )
        bad_res = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql})"
        ).fetchone()
        # All 3 invoices fan out (INV-100 x2 in both sources, INV-101 x2 payments) -> 3 failing keys!
        self.assertEqual(bad_res, (3, 160000))

        # Fixed model pre-aggregating payments by (source_relation, invoice_id) and joining on composite key
        conn.execute("DROP TABLE int_invoices_with_payments")
        conn.execute(
            """
            CREATE TABLE int_invoices_with_payments AS
            WITH pay_summary AS (
                SELECT source_relation, invoice_id, sum(paid_cents) AS paid_cents
                FROM stg_payments
                GROUP BY source_relation, invoice_id
            )
            SELECT i.source_relation, i.invoice_id, i.invoice_date, i.invoice_cents, coalesce(p.paid_cents, 0) AS paid_cents
            FROM stg_invoices i
            LEFT JOIN pay_summary p
                ON i.source_relation = p.source_relation
               AND i.invoice_id = p.invoice_id
            """
        )
        good_res = conn.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql})"
        ).fetchone()
        self.assertEqual(good_res, (0, 0))
        conn.close()


class TestCounterfactualAndVerifier(unittest.TestCase):
    def test_case_004_latent_bug_detection_and_verification(self) -> None:
        matrix = CounterfactualMatrix(
            old_on_baseline_cents=10_000_000,
            new_on_baseline_cents=10_000_000,
            old_on_current_cents=9_300_000,
            new_on_current_cents=8_200_000,
        )
        dec = compute_counterfactual_attribution(matrix)
        self.assertEqual(dec.observed_delta_cents, -1_800_000)
        self.assertEqual(dec.input_shift_under_old_sql_cents, -700_000)
        self.assertEqual(dec.code_effect_on_current_cents, -1_100_000)
        self.assertEqual(dec.code_effect_on_baseline_cents, 0)
        self.assertEqual(dec.interaction_cents, -1_100_000)
        self.assertTrue(dec.latent_bug_exposed_by_new_data)

        c_src = EffectClaim("c1", "source_change", "source", -700_000, ("D1",))
        c_pipe = EffectClaim(
            "c2",
            "pipeline_join_change",
            "int_orders_with_store",
            -1_100_000,
            ("P1", "P2"),
            frozenset({f"o{i}" for i in range(60)}),
        )
        report = verify_incident_claims(
            alert_observed_delta_cents=-1_800_000,
            replayed_observed_delta_cents=-1_800_000,
            claims=[c_src, c_pipe],
            approved_evidence_ids={"D1", "P1", "P2"},
            has_independent_source_control=True,
            failing_key_count_from_row_diff=60, has_declared_contract=True,
            proof=ReplayProof(CounterfactualMatrix(10000000,10000000,9300000,8200000),
                              AttributionMode.HISTORICAL_PUBLISHED, c_pipe.stage,
                              c_pipe.affected_keys, frozenset({"P1","P2"}),
                              (10000000,9300000), frozenset({"D1"})),
        )
        self.assertEqual(report.verdict, "complete")
        self.assertEqual(report.residual_cents, 0)
        self.assertTrue(report.eligible_for_draft_pr)

        # Scenario A04: Remove independent source control -> partial report, PR blocked!
        partial_report = verify_incident_claims(
            alert_observed_delta_cents=-1_800_000,
            replayed_observed_delta_cents=-1_800_000,
            claims=[c_src, c_pipe],
            approved_evidence_ids={"D1", "P1", "P2"},
            has_independent_source_control=False,
            failing_key_count_from_row_diff=60, has_declared_contract=True,
            proof=ReplayProof(CounterfactualMatrix(10000000,10000000,9300000,8200000),
                              AttributionMode.HISTORICAL_PUBLISHED, c_pipe.stage,
                              c_pipe.affected_keys, frozenset({"P1","P2"}),
                              (10000000,9300000), frozenset({"D1"})),
        )
        self.assertEqual(partial_report.verdict, "partial")
        self.assertEqual(partial_report.residual_cents, -700_000)
        self.assertFalse(partial_report.eligible_for_draft_pr)

    def test_interaction_modes_scenario_a08(self) -> None:
        matrix = CounterfactualMatrix(
            old_on_baseline_cents=100,
            new_on_baseline_cents=120,
            old_on_current_cents=90,
            new_on_current_cents=100,
        )
        hist = compute_counterfactual_attribution(matrix, AttributionMode.HISTORICAL_PUBLISHED)
        self.assertEqual(hist.observed_delta_cents, 0)
        self.assertEqual(hist.primary_data_contribution_cents, -10)
        self.assertEqual(hist.primary_code_contribution_cents, 10)
        self.assertEqual(hist.code_effect_on_baseline_cents, 20)
        self.assertEqual(hist.interaction_cents, -10)

        repub = compute_counterfactual_attribution(matrix, AttributionMode.REPUBLISHED_NEW_SQL)
        self.assertEqual(repub.observed_delta_cents, -20)
        self.assertEqual(repub.primary_data_contribution_cents, -10)
        self.assertEqual(repub.primary_code_contribution_cents, -10)


class TestReliabilityAnd2026Guards(unittest.TestCase):
    def test_turn_visibility_and_handoff_and_merge(self) -> None:
        guard = TurnVisibilityGuard("run_01")
        guard.register_tool_evidence(
            EvidenceRecord("E_DATA_1", "run_01", "data_investigator", 1, "qh1", "sh1")
        )
        guard.register_tool_evidence(
            EvidenceRecord("E_PIPE_1", "run_01", "pipeline_investigator", 2, "qh2", "sh1")
        )

        # Same-turn citation (turn 2 citing turn 2 evidence) must fail
        f_same_turn = FindingRecord(
            "F1", "run_01", "pipeline_investigator", "join", "bad join", "join_key", ("E_PIPE_1",)
        )
        ok, reason = guard.validate_submission(finding=f_same_turn, response_turn=2)
        self.assertFalse(ok)
        self.assertIn("invisible_or_same_turn", str(reason))

        # Next turn (turn 3) succeeds for owner, fails for other role without handoff
        ok_owner, _ = guard.validate_submission(finding=f_same_turn, response_turn=3)
        self.assertTrue(ok_owner)

        f_cross_role = FindingRecord(
            "F2", "run_01", "pipeline_investigator", "source", "src drop", "source", ("E_DATA_1",)
        )
        ok_cross, _ = guard.validate_submission(finding=f_cross_role, response_turn=3)
        self.assertFalse(ok_cross)

        # Explicit handoff at turn 2 unlocks E_DATA_1 at turn 3
        guard.record_handoff(
            HandoffPacket("HP1", "run_01", "data_investigator", "pipeline_investigator", ("E_DATA_1",), "check overlap", 2)
        )
        ok_after_handoff, _ = guard.validate_submission(finding=f_cross_role, response_turn=3)
        self.assertTrue(ok_after_handoff)

        # Arrival-order-independent merge with conflict detection
        f_a = FindingRecord("FA", "run_01", "data", "int_orders", "h1", "dup_load", ("E_DATA_1",))
        f_b = FindingRecord("FB", "run_01", "pipe", "int_orders", "h2", "join_fanout", ("E_PIPE_1",))
        m1 = merge_worker_findings([f_b, f_a, f_b])
        m2 = merge_worker_findings([f_a, f_b])
        self.assertEqual(m1.findings, m2.findings)
        self.assertEqual(m1.duplicate_deliveries_ignored, 1)
        self.assertEqual(m1.conflicts, (("int_orders", "FA", "FB"),))

    def test_2026_reasoning_budget_ledger_and_timeout_quarantine(self) -> None:
        pricing = ModelPricing(
            model_id="frontier-2026",
            input_micro_usd_per_1m=2_000_000,         # $2.00 / 1M
            cached_input_micro_usd_per_1m=200_000,    # $0.20 / 1M
            output_micro_usd_per_1m=10_000_000,       # $10.00 / 1M
            reasoning_micro_usd_per_1m=10_000_000,    # $10.00 / 1M
        )
        ledger = ReservationLedger(
            pricing=pricing,
            max_total_micro_usd=100_000,  # $0.10 cap
            max_total_tokens=20_000,
            live_mode=True,
        )
        reserved = ledger.reserve(
            TokenReservationRequest("r1", "data", estimated_input_tokens=2000, max_output_tokens=1000, max_reasoning_tokens=4000)
        )
        self.assertEqual(reserved, 54_000)  # $0.004 + $0.010 + $0.040 = $0.054

        # Second parallel worker requesting another $0.054 exceeds $0.10 cap!
        with self.assertRaises(BudgetExceededError):
            ledger.reserve(
                TokenReservationRequest("r2", "pipe", estimated_input_tokens=2000, max_output_tokens=1000, max_reasoning_tokens=4000)
            )

        # Timeout quarantines r1 budget instead of releasing it
        ledger.mark_uncertain_timeout("r1")
        self.assertEqual(ledger.summary()["uncertain_quarantined_micro_usd"], 54_000)
        self.assertEqual(ledger.summary()["remaining_micro_usd"], 46_000)

    def test_ast_join_guard_and_witness_minimizer_and_sandbox_and_otel(self) -> None:
        broken_sql = (
            "SELECT o.order_id, o.business_date, o.net_cents, s.store_name "
            "FROM stg_orders o JOIN stg_stores s ON o.store_code = s.store_code "
            "WHERE o.status = 'completed'"
        )
        valid_patch = (
            "SELECT o.order_id, o.business_date, o.net_cents, s.store_name "
            "FROM stg_orders o JOIN stg_stores s ON o.store_id = s.store_id "
            "WHERE o.status = 'completed'"
        )
        sneaky_where_patch = (
            "SELECT o.order_id, o.business_date, o.net_cents, s.store_name "
            "FROM stg_orders o JOIN stg_stores s ON o.store_id = s.store_id "
            "WHERE o.status = 'completed' AND o.store_code IS NOT NULL"
        )
        joins = extract_joins(broken_sql)
        self.assertEqual(len(joins), 1)

        ok, _ = verify_patch_is_join_only(
            original_sql=broken_sql,
            patched_sql=valid_patch,
            allowed_join_columns=["store_id"],
        )
        self.assertTrue(ok)

        ok_sneaky, reason_sneaky = verify_patch_is_join_only(
            original_sql=broken_sql,
            patched_sql=sneaky_where_patch,
            allowed_join_columns=["store_id"],
        )
        self.assertFalse(ok_sneaky)
        self.assertIn("modified", reason_sneaky)

        # Witness minimizer & dbt unit_tests YAML
        rows = [
            {"order_id": "o1", "store_id": "s1", "customer_email": "alice@example.com", "net_cents": 1000},
            {"order_id": "o2", "store_id": "s2", "customer_email": "bob@example.com", "net_cents": 2000},
            {"order_id": "o3", "store_id": "s2", "customer_email": "carol@example.com", "net_cents": 3000},
        ]
        witness = minimize_witness_rows(
            source_rows=rows,
            business_key=["order_id"],
            failing_keys=[("o2",), ("o3",)],
            preserve_columns=["store_id", "net_cents"],
        )
        self.assertEqual([r["order_id"] for r in witness], ["o1", "o2"])
        self.assertNotEqual(witness[0]["customer_email"], "alice@example.com")
        yaml_text = generate_dbt_unit_test_yaml(
            test_name="unit_int_orders_with_store_join",
            target_model="int_orders_with_store",
            description="Minimal witness regression test",
            given_inputs={"stg_orders": (["order_id", "store_id", "net_cents"], witness)},
            expected_columns=["order_id", "net_cents"],
            expected_rows=witness,
        )
        self.assertIn("unit_tests:", yaml_text)
        self.assertIn("format: dict", yaml_text)

        # Isolated dbt env (.dbt/leases fix) + DuckDB 2.0 hardening + OTel spans
        with isolated_dbt_env({"OPENAI_API_KEY": "secret", "PATH": "/usr/bin"}) as (_tmp_root, env):
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertTrue((Path(env["HOME"]) / ".dbt").is_dir())
            self.assertEqual(env["LANGGRAPH_STRICT_MSGPACK"], "true")

        lock_stmts = build_duckdb_2_hardening_sql()
        self.assertEqual(lock_stmts[-1], "SET lock_configuration = true")

        recorder = GenAISpanRecorder(run_id="run_otel_1")
        with recorder.agent_span(agent_name="pipeline_investigator", operation="investigate") as sp:
            sp.attributes["gen_ai.usage.input_tokens"] = 512
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "trace.otel.jsonl"
            recorder.export_jsonl(out_file)
            text = out_file.read_text(encoding="utf-8")
            self.assertIn("pipeline_investigator", text)


if __name__ == "__main__":
    unittest.main()
