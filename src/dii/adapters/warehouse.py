"""Read-only warehouse adapters (DuckDB default, optional Postgres; extensible to Snowflake/BigQuery)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Protocol

from dii.snapshot import open_readonly


class WarehouseAdapter(Protocol):
    dialect: str

    def query(self, sql: str, params: list[Any] | None = None) -> tuple[list[str], list[tuple]]:
        """Execute a read-only parameterized query and return (column_names, rows)."""
        ...

    def interrupt(self) -> None:
        """Best-effort cancellation of any in-flight queries on this adapter."""
        ...

    def close(self) -> None:
        ...


class DuckDBAdapter:
    """Read-only, sandboxed DuckDB adapter using isolated cursors per query."""

    dialect = "duckdb"

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self._cm = open_readonly(self.db_path)
        self._con = self._cm.__enter__()
        self._lock = threading.Lock()
        self._active_cursors: set[Any] = set()

    def query(self, sql: str, params: list[Any] | None = None) -> tuple[list[str], list[tuple]]:
        if self._con is None:
            raise RuntimeError("DuckDBAdapter is closed")
        cur = self._con.cursor()
        with self._lock:
            self._active_cursors.add(cur)
        try:
            cur.execute(sql, params or [])
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
            return cols, rows
        finally:
            with self._lock:
                self._active_cursors.discard(cur)
            cur.close()

    def interrupt(self) -> None:
        with self._lock:
            cursors = list(self._active_cursors)
            con = self._con
        for cur in cursors:
            try:
                cur.interrupt()
            except Exception:
                continue
        if con is not None:
            try:
                con.interrupt()
            except Exception:
                return

    def close(self) -> None:
        if self._cm is not None:
            self._cm.__exit__(None, None, None)
            self._cm = None
            self._con = None

    def __enter__(self) -> DuckDBAdapter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class PostgresAdapter:
    """Read-only PostgreSQL adapter (requires optional extra `psycopg[binary]`)."""

    dialect = "postgres"

    def __init__(self, dsn: str, statement_timeout_ms: int = 15_000):
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "PostgresAdapter requires `psycopg`; install with `uv sync --extra postgres`."
            ) from exc
        self._con = psycopg.connect(dsn, autocommit=True)
        self._con.execute("SET default_transaction_read_only = on")
        self._con.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")

    def query(self, sql: str, params: list[Any] | None = None) -> tuple[list[str], list[tuple]]:
        with self._con.cursor() as cur:
            cur.execute(sql, params or [])
            rows = cur.fetchall()
            cols = [d.name for d in (cur.description or [])]
            return cols, rows

    def interrupt(self) -> None:
        try:
            self._con.cancel()
        except Exception:
            return

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> PostgresAdapter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
