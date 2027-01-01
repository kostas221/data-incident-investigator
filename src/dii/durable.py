"""Durable execution helpers: deterministic idempotency keys & LangGraph checkpointer factory."""

from __future__ import annotations

import hashlib
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator


def idempotency_key(thread_id: str, case_id: str, snapshot_sha256: str, step: str) -> str:
    """Deterministic key so retried nodes/webhooks never duplicate external side effects."""
    raw = f"{thread_id}:{case_id}:{snapshot_sha256}:{step}".encode("utf-8")
    return "idem_" + hashlib.sha256(raw).hexdigest()[:24]


@asynccontextmanager
async def open_checkpointer(db_uri: str | None = None) -> AsyncIterator[object]:
    """Return AsyncPostgresSaver when `db_uri` (or DII_CHECKPOINT_DB_URI) is set; else InMemorySaver.

    Does NOT run schema migrations in the hot request path — call `migrate_checkpointer()` during deploy.
    """
    uri = db_uri or os.environ.get("DII_CHECKPOINT_DB_URI")
    if uri:
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "AsyncPostgresSaver requires `langgraph-checkpoint-postgres`; install with `uv sync --extra postgres`."
            ) from exc
        async with AsyncPostgresSaver.from_conn_string(uri) as saver:
            yield saver
        return
    from langgraph.checkpoint.memory import InMemorySaver

    yield InMemorySaver()


async def migrate_checkpointer(db_uri: str) -> None:
    """Explicit deployment-time migration step for LangGraph Postgres checkpoint tables."""
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "AsyncPostgresSaver requires `langgraph-checkpoint-postgres`; install with `uv sync --extra postgres`."
        ) from exc
    async with AsyncPostgresSaver.from_conn_string(db_uri) as saver:
        await saver.setup()
