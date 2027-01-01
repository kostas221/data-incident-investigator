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
