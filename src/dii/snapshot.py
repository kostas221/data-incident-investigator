"""Read-only access to a case snapshot written by dbt."""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import duckdb

# Must match dbt_project/models/sources.yml
SOURCE_SCHEMAS = {"shop": "raw"}


@contextmanager
def open_readonly(db_path: Path | str) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a snapshot read-only with external access disabled. Investigators can never mutate or escape."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # DuckDB locks configuration per database instance, so nested read-only opens share the lock.
        locked_row = con.execute("select current_setting('lock_configuration')").fetchone()
        if not (locked_row and locked_row[0]):
            con.execute("set TimeZone = 'UTC'")
            con.execute("set enable_external_access = false")
            con.execute("set lock_configuration = true")
        yield con
    finally:
        con.close()


_REF = re.compile(r"\{\{\s*ref\(\s*['\"](\w+)['\"]\s*\)\s*\}\}")
_SOURCE = re.compile(r"\{\{\s*source\(\s*['\"](\w+)['\"]\s*,\s*['\"](\w+)['\"]\s*\)\s*\}\}")


def render_model_sql(sql: str) -> str:
    """Render the ref()/source() subset of Jinja that our models use, against the snapshot schemas.

    Deliberately minimal: any other Jinja is an error, so a version comparison never runs SQL
    that differs from what dbt would have compiled.
    """
    rendered = _REF.sub(lambda m: f"main.{m.group(1)}", sql)
    rendered = _SOURCE.sub(lambda m: f"{SOURCE_SCHEMAS[m.group(1)]}.{m.group(2)}", rendered)
    if "{{" in rendered or "{%" in rendered:
        raise ValueError("unsupported Jinja in model SQL")
    return rendered.strip().rstrip(";")
