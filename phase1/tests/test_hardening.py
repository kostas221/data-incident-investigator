"""Regression tests for Lead AI Engineer audit hardening fixes."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from contract_attribution import PROJECT, REPO, analyze
from contracts import relation
from dii_v1_1_kit import detect_left_join_null_rejection, verify_patch_is_join_only
from doctor import run_doctor
from investigation import investigate
from remediation import transform
from serve import create_app
from service_worker import _redact_error


class AuditHardeningTests(unittest.TestCase):
    def test_c01_detects_coalesce_null_rejection_and_ctes(self):
        # COALESCE fallback 'inactive' fails = 'active' -> NULL rows ARE rejected!
        bad_coalesce = (
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id "
            "WHERE COALESCE(s.status, 'inactive') = 'active'"
        )
        self.assertEqual(len(detect_left_join_null_rejection(bad_coalesce)), 1)

        # COALESCE fallback 'active' satisfies = 'active' -> NULL rows ARE preserved!
        safe_coalesce = (
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id "
            "WHERE COALESCE(s.status, 'active') = 'active'"
        )
        self.assertEqual(detect_left_join_null_rejection(safe_coalesce), [])

        # COALESCE fallback not in IN-list -> NULL rejected!
        bad_in = (
            "SELECT o.id FROM orders o LEFT JOIN stores s ON o.store_id = s.store_id "
            "WHERE COALESCE(s.region, 'NONE') IN ('EU', 'US')"
        )
        self.assertEqual(len(detect_left_join_null_rejection(bad_in)), 1)

        # Collapsed LEFT JOIN buried inside a CTE
        cte_sql = """
            WITH joined AS (
                SELECT o.id, s.status
                FROM orders o
                LEFT JOIN stores s ON o.store_id = s.store_id
                WHERE s.status = 'active'
            )
            SELECT * FROM joined
        """
        findings = detect_left_join_null_rejection(cte_sql)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].right_table, "stores")

    def test_canonical_composite_join_accepts_reordered_keys_and_swapped_operands(self):
        orig = (
            "SELECT i.invoice_id, i.invoice_cents "
            "FROM main.stg_invoices AS i "
            "LEFT JOIN main.int_payment_summary AS p ON i.invoice_id = p.invoice_id"
        )
        reordered = (
            "SELECT i.invoice_id, i.invoice_cents "
            "FROM main.stg_invoices AS i "
            "LEFT JOIN main.int_payment_summary AS p "
            "ON p.invoice_id = i.invoice_id AND i.source_relation = p.source_relation"
        )
        self.assertEqual(
            verify_patch_is_join_only(
                original_sql=orig,
                patched_sql=reordered,
                allowed_join_columns=["source_relation", "invoice_id"],
            ),
            (True, "ok_ast_verified"),
        )
        # Missing key still rejected
        self.assertFalse(
            verify_patch_is_join_only(
                original_sql=orig,
                patched_sql=orig + " AND p.invoice_id = i.invoice_id",
                allowed_join_columns=["source_relation", "invoice_id"],
            )[0]
        )

    def test_remediation_transform_preserves_where_clause_and_trailing_comment(self):
        broken = (
            b"select o.order_id, o.net_cents\n"
            b"from {{ ref('stg_orders') }} as o\n"
            b"inner join {{ ref('stg_stores') }} as s\n"
            b"    on o.store_code = s.store_code\n"
            b"where o.net_cents >= 0 -- keep comment\n"
        )
        reference = broken.replace(b"o.store_code = s.store_code", b"o.store_id = s.store_id")
        bindings = {name: relation("main." + name) for name in ("stg_orders", "stg_stores")}
        candidate, _ = transform(broken, reference, bindings, ("store_id",))
        self.assertIn(b"o.store_id = s.store_id", candidate)
        self.assertIn(b"where o.net_cents >= 0 -- keep comment", candidate)

    def test_otel_spans_emit_standard_genai_usage_and_model_attributes(self):
        lock = json.loads((PROJECT / "projects/case_004.lock.json").read_text(encoding="utf-8"))
        incident = analyze(
            REPO / "demo/case_004",
            PROJECT / "projects/shop.json",
            REPO / "dbt_project/models/fct_daily_revenue.sql",
            lock,
        )
        _, trace = investigate(incident, "team")
        worker_spans = [s for s in trace.spans() if s.name.startswith("invoke_agent ")]
        self.assertTrue(worker_spans)
        for span in worker_spans:
            self.assertEqual(span.attributes["gen_ai.request.model"], "offline_simulated")
            self.assertEqual(span.attributes["gen_ai.usage.input_tokens"], 0)
            self.assertEqual(span.attributes["gen_ai.usage.output_tokens"], 0)
            self.assertEqual(span.attributes["gen_ai.response.finish_reasons"], "stop")

    def test_secret_redaction_for_worker_logs(self):
        exc = RuntimeError("Failed with sk-1234567890abcdef and Bearer secret_token_xyz123 and ghp_abcdefghijklmnopqrst")
        redacted = _redact_error(exc)
        self.assertNotIn("sk-1234567890abcdef", redacted)
        self.assertNotIn("secret_token_xyz123", redacted)
        self.assertNotIn("ghp_abcdefghijklmnopqrst", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_loopback_origin_guard_rejects_cross_origin_mutations(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "origin.sqlite")
            with TestClient(create_app(db, workers=0), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as c:
                evil = c.post(
                    "/v1/incidents",
                    json={"preset": "shop"},
                    headers={"Idempotency-Key": uuid4().hex, "Origin": "https://evil.example"},
                )
                self.assertEqual(evil.status_code, 403)
                good = c.post(
                    "/v1/incidents",
                    json={"preset": "shop"},
                    headers={"Idempotency-Key": uuid4().hex, "Origin": "http://127.0.0.1:8000"},
                )
                self.assertEqual(good.status_code, 201)

    def test_doctor_preflight_passes(self):
        report = run_doctor()
        self.assertTrue(report["ok"], report)
        self.assertIn("dbt_cli", report["checks"])
        self.assertIn("dbt_leases_writable", report["checks"])

    def test_idempotency_request_ttl_pruning(self):
        import time
        from service_store import Store

        with tempfile.TemporaryDirectory() as folder:
            store = Store(str(Path(folder) / "ttl.sqlite"))
            try:
                old_ts = time.time() - 10 * 86_400
                store.request("old-done", "sig1", lambda: {"ok": True})
                store.request("fresh-done", "sig2", lambda: {"ok": True})
                with store.transaction():
                    store.sql("UPDATE dii_requests SET created_at=? WHERE request_key=?", old_ts, "old-done")
                    # Simulate an old in-flight request that has not completed yet.
                    store.sql(
                        "INSERT INTO dii_requests(request_key,signature,response,created_at) VALUES (?,?,NULL,?)",
                        "old-inflight", "sig3", old_ts,
                    )

                with self.assertRaises(ValueError):
                    store.prune_requests(-1)

                deleted = store.prune_requests(7 * 86_400)
                self.assertEqual(deleted, 1)
                with store.transaction(False):
                    remaining = {row[0] for row in store.sql("SELECT request_key FROM dii_requests").fetchall()}
                self.assertEqual(remaining, {"fresh-done", "old-inflight"})
            finally:
                store.db.close()

    def test_project_spec_remediation_policy_loaded_from_json_and_validated(self):
        from contracts import ContractError, ProjectSpec

        shop = ProjectSpec.load((PROJECT / "projects/shop.json").read_bytes())
        inv = ProjectSpec.load((PROJECT / "projects/invoices/project.json").read_bytes())
        self.assertEqual(shop.remediation_policy.allowed_join_columns, ("store_id",))
        self.assertEqual(inv.remediation_policy.allowed_join_columns, ("source_relation", "invoice_id"))

        bad_raw = json.loads((PROJECT / "projects/shop.json").read_text(encoding="utf-8"))
        bad_raw["remediation_policy"]["extra"] = 1
        with self.assertRaises(ContractError):
            ProjectSpec.load(json.dumps(bad_raw).encode("utf-8"))

    def test_event_condition_wakeup_on_commit(self):
        import threading
        from service_store import Store
        from service_worker import catalog

        with tempfile.TemporaryDirectory() as folder:
            store = Store(str(Path(folder) / "wake.sqlite"))
            try:
                with store.transaction():
                    inc = store.incident(catalog()[0])
                token = store.event_token()
                result: dict[str, int] = {}

                def waiter():
                    result["next"] = store.wait_for_event(token, timeout=3.0)

                t = threading.Thread(target=waiter)
                t.start()
                with store.transaction():
                    store.enqueue(inc["incident_id"], {"route": "rules"})
                t.join(timeout=2.0)
                self.assertFalse(t.is_alive())
                self.assertGreater(result["next"], token)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
