"""Opt-in live PostgreSQL integration tests (set DII_TEST_POSTGRES_DSN to run).

Verifies that PostgresAdapter (strict read-only + statement timeout) and durable.py
(migrate_checkpointer + AsyncPostgresSaver) actually work against real PostgreSQL 17.
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from dii.adapters.warehouse import PostgresAdapter
from dii.durable import migrate_checkpointer, open_checkpointer

DSN = os.environ.get("DII_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="DII_TEST_POSTGRES_DSN not set")


def test_postgres_adapter_reads_and_blocks_writes():
    import psycopg  # type: ignore[import-not-found]

    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS dii_smoke_orders")
        admin.execute("CREATE TABLE dii_smoke_orders (order_id text primary key, net_cents bigint)")
        admin.execute("INSERT INTO dii_smoke_orders VALUES ('o1', 10000), ('o2', 25000)")

    try:
        with PostgresAdapter(DSN, statement_timeout_ms=5000) as adapter:
            cols, rows = adapter.query(
                "SELECT order_id, net_cents FROM dii_smoke_orders WHERE net_cents >= %s ORDER BY order_id",
                [10000],
            )
            assert cols == ["order_id", "net_cents"]
            assert rows == [("o1", 10000), ("o2", 25000)]

            # Must strictly reject any mutation on the read-only adapter.
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                adapter.query("DELETE FROM dii_smoke_orders")
    finally:
        with psycopg.connect(DSN, autocommit=True) as admin:
            admin.execute("DROP TABLE IF EXISTS dii_smoke_orders")


def test_async_postgres_checkpointer_migrate_and_roundtrip():
    async def run():
        await migrate_checkpointer(DSN)
        async with open_checkpointer(DSN) as saver:
            assert type(saver).__name__ == "AsyncPostgresSaver"
            cfg = {"configurable": {"thread_id": "dii-smoke-thread", "checkpoint_ns": ""}}
            checkpoint = {
                "v": 4,
                "id": "00000000-0000-0000-0000-000000000001",
                "ts": "2027-01-01T00:00:00+00:00",
                "channel_values": {"round": 1},
                "channel_versions": {"round": 1},
                "versions_seen": {},
            }
            await saver.aput(cfg, checkpoint, {"source": "input", "step": 1, "parents": {}}, {})
            loaded = await saver.aget_tuple(cfg)
            assert loaded is not None
            assert loaded.checkpoint["channel_values"] == {"round": 1}

    if sys.platform == "win32":
        asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(run())


def test_postgres_full_investigation_end_to_end(tmp_path):
    """Run a complete Investigation + baseline.investigate + evaluate directly against live PostgreSQL 17."""
    import json
    import psycopg  # type: ignore[import-not-found]

    from dii.adapters.config import IncidentConfig, JoinSpec, StageSpec
    from dii.baseline import investigate
    from dii.claims import evaluate
    from dii.evidence import Investigation

    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute("DROP SCHEMA IF EXISTS dii_raw CASCADE")
        admin.execute("DROP SCHEMA IF EXISTS dii_ctrl CASCADE")
        admin.execute("DROP SCHEMA IF EXISTS dii_main CASCADE")
        admin.execute("CREATE SCHEMA dii_raw")
        admin.execute("CREATE SCHEMA dii_ctrl")
        admin.execute("CREATE SCHEMA dii_main")
        admin.execute(
            "CREATE TABLE dii_raw.orders (order_id text, status text, gross_cents bigint, "
            "refund_cents bigint, ordered_at timestamptz)"
        )
        admin.execute("CREATE TABLE dii_ctrl.daily_totals (business_date date, net_revenue_cents bigint)")
        admin.execute(
            "CREATE TABLE dii_main.stg_orders (order_id text, business_date date, net_cents bigint, "
            "store_id int, store_code text)"
        )
        admin.execute("CREATE TABLE dii_main.stg_stores (store_id int, store_code text)")
        admin.execute(
            "CREATE TABLE dii_main.int_orders_with_store (order_id text, business_date date, net_cents bigint, "
            "store_id int, store_code text)"
        )
        admin.execute("CREATE TABLE dii_main.fct_daily_revenue (business_date date, net_revenue_cents bigint)")

        admin.execute("INSERT INTO dii_main.stg_stores VALUES (1, 'GR-001')")
        admin.execute("INSERT INTO dii_ctrl.daily_totals VALUES ('2026-11-23', 10000000), ('2026-11-30', 10000000)")
        # Baseline: all stages equal 10,000,000
        admin.execute("INSERT INTO dii_raw.orders VALUES ('o1', 'completed', 10000000, 0, '2026-11-23T10:00:00+02:00')")
        admin.execute("INSERT INTO dii_main.stg_orders VALUES ('o1', '2026-11-23', 10000000, 1, 'GR-001')")
        admin.execute("INSERT INTO dii_main.int_orders_with_store VALUES ('o1', '2026-11-23', 10000000, 1, 'GR-001')")
        admin.execute("INSERT INTO dii_main.fct_daily_revenue VALUES ('2026-11-23', 10000000)")
        # Current: -800k load_loss in raw.orders + -200k staging_change in stg_orders -> -1,000,000 total
        admin.execute("INSERT INTO dii_raw.orders VALUES ('o2', 'completed', 9200000, 0, '2026-11-30T10:00:00+02:00')")
        admin.execute("INSERT INTO dii_main.stg_orders VALUES ('o2', '2026-11-30', 9000000, 1, 'GR-001')")
        admin.execute("INSERT INTO dii_main.int_orders_with_store VALUES ('o2', '2026-11-30', 9000000, 1, 'GR-001')")
        admin.execute("INSERT INTO dii_main.fct_daily_revenue VALUES ('2026-11-30', 9000000)")

    case_dir = tmp_path / "pg_case"
    case_dir.mkdir()
    (case_dir / "snapshot.meta").write_text("pg17-live", encoding="utf-8")
    (case_dir / "case.json").write_text(json.dumps({
        "case_id": "case_pg_e2e",
        "snapshot": "snapshot.meta",
        "observed_at": "2026-12-01T08:00:00+02:00",
        "run": {"invocation_id": "run-pg-e2e"},
        "alert": {
            "metric": "daily_net_revenue",
            "baseline_period": "2026-11-23",
            "current_period": "2026-11-30",
            "baseline_cents": 10000000,
            "observed_cents": 9000000,
            "delta_cents": -1000000,
        },
        "deployments": [],
    }), encoding="utf-8")

    cfg = IncidentConfig(
        metric="daily_net_revenue",
        timezone="Europe/Athens",
        source_control_table="dii_ctrl.daily_totals",
        raw_orders_table="dii_raw.orders",
        stages=[
            StageSpec(name="loaded", relation="dii_main.stg_orders", measure_column="net_cents"),
            StageSpec(name="int_orders_with_store", relation="dii_main.int_orders_with_store", measure_column="net_cents"),
            StageSpec(name="fct_daily_revenue", relation="dii_main.fct_daily_revenue", measure_column="net_revenue_cents"),
        ],
        joins=[
            JoinSpec(
                model="int_orders_with_store",
                upstream="dii_main.stg_orders",
                lookup="dii_main.stg_stores",
                row_key="order_id",
                candidate_keys=["store_id", "store_code"],
            )
        ],
    )

    try:
        with PostgresAdapter(DSN, statement_timeout_ms=5000) as adapter:
            with Investigation(case_dir, config=cfg, adapter=adapter) as inv:
                report = investigate(inv)
                ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        assert ev.status == "fully_explained" and ev.unexplained_cents == 0
        accepted = {(v.claim.claim_type, v.claim.amount_cents, v.proof) for v in ev.accepted}
        assert accepted == {
            ("staging_change", -200_000, "raw_vs_staging_reconciliation"),
            ("load_loss", -800_000, "raw_source_load_gap"),
        }
    finally:
        with psycopg.connect(DSN, autocommit=True) as admin:
            admin.execute("DROP SCHEMA IF EXISTS dii_raw CASCADE")
            admin.execute("DROP SCHEMA IF EXISTS dii_ctrl CASCADE")
            admin.execute("DROP SCHEMA IF EXISTS dii_main CASCADE")
