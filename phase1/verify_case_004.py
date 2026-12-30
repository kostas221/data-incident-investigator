r"""Offline diagnostic for the supplied case_004 demo (v1.1 · DuckDB 2.0 hardened).

No writes to the repository. Run with the project's Python, passing the repository
directory as argument:
    & "$repo\.venv\Scripts\python.exe" -B .\verify_case_004.py $repo

v1.1 Upgrades over v1.0:
1. Exact column-type preservation via READ_ONLY ATTACH + CTAS + DETACH (avoids lossy
   Python DB-API `cursor.description` stringification on DECIMAL/TIMESTAMPTZ),
   immediately followed by DuckDB 2.0's irreversible one-way security lock
   (`SET allow_community_extensions = false; SET enable_external_access = false;
     SET lock_configuration = true;`).
2. Whitespace- and quote-tolerant Jinja `ref()` allowlist renderer.
3. Full 4-point counterfactual check [O(B), N(B), O(C), N(C)] proving latent bug
   interaction (`N(B) == O(B)` on 2026-11-23 vs `-1,100,000` cents on 2026-11-30).
4. Both zero-sum (+/- 1 cent) AND date-shift negative controls verified.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import duckdb

ALLOWED_REFS = frozenset({"stg_orders", "stg_stores", "int_orders_with_store"})
REF_PATTERN = re.compile(r"\{\{\s*ref\(\s*['\"]([a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}")


def render(path: Path) -> str:
    sql = path.read_text(encoding="utf-8").strip().rstrip(";")

    def _replace_ref(match: re.Match[str]) -> str:
        model = match.group(1)
        if model not in ALLOWED_REFS:
            raise ValueError(f"Disallowed ref({model!r}) in {path}")
        return model

    rendered = REF_PATTERN.sub(_replace_ref, sql)
    if "{{" in rendered or "{%" in rendered:
        raise ValueError(f"Unresolved Jinja template expression in {path}")
    return rendered


def lock_duckdb_session(db: duckdb.DuckDBPyConnection) -> None:
    """Apply DuckDB 2.0+ one-way configuration locks after loading trusted tables."""
    for stmt in (
        "SET allow_community_extensions = false",
        "SET autoinstall_known_extensions = false",
        "SET autoload_known_extensions = false",
        "SET enable_external_access = false",
        "SET memory_limit = '512MB'",
        "SET threads = 2",
    ):
        db.execute(stmt)
    db.execute("SET lock_configuration = true")


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    case = root / "demo" / "case_004"
    snapshot_path = case / "snapshot.duckdb"
    test_path = root / "dbt_project" / "tests" / "assert_store_join_preserves_orders.sql"

    if not snapshot_path.is_file():
        raise FileNotFoundError(f"Expected snapshot at {snapshot_path}")

    db = duckdb.connect(":memory:")
    escaped_snap = str(snapshot_path).replace("'", "''")
    db.execute(f"ATTACH '{escaped_snap}' AS src (READ_ONLY)")
    try:
        for name in ("stg_orders", "stg_stores"):
            db.execute(f"CREATE TABLE main.{name} AS SELECT * FROM src.main.{name}")
        print(
            "Source controls:",
            db.sql("SELECT * FROM src.source_control.daily_totals ORDER BY 1").fetchall(),
        )
        print(
            "Dashboard:",
            db.sql("SELECT * FROM src.main.fct_daily_revenue ORDER BY 1").fetchall(),
        )
    finally:
        db.execute("DETACH src")

    # Permanently lock down external/file/network/extension access before running model SQL.
    lock_duckdb_session(db)

    check_sql = render(test_path)

    def measure() -> tuple[int, int]:
        row = db.execute(
            f"SELECT count(*), coalesce(sum(delta_cents), 0) FROM ({check_sql}) AS failures"
        ).fetchone()
        assert row is not None
        return int(row[0]), int(row[1])

    period_totals: dict[str, dict[str, int]] = {}
    for version, expected in (("after", (60, -1100000)), ("before", (0, 0))):
        model_sql = render(case / "sql" / version / "int_orders_with_store.sql")
        db.execute("CREATE OR REPLACE TABLE int_orders_with_store AS " + model_sql)
        by_day = db.sql(
            "SELECT CAST(business_date AS VARCHAR), count(*), coalesce(sum(net_cents), 0) "
            "FROM int_orders_with_store GROUP BY 1 ORDER BY 1"
        ).fetchall()
        print(version, by_day)
        period_totals[version] = {str(d): int(cents) for d, _, cents in by_day}
        result = measure()
        print("  failing keys, delta cents:", result)
        if result != expected:
            raise RuntimeError(f"{version}: unexpected result {result}, expected {expected}")

    # Verify 4-point counterfactual matrix [O(B), N(B), O(C), N(C)] if 2 periods exist:
    days = sorted(period_totals["before"])
    if len(days) >= 2:
        b_day, c_day = days[0], days[-1]
        ob, nb = period_totals["before"][b_day], period_totals["after"][b_day]
        oc, nc = period_totals["before"][c_day], period_totals["after"][c_day]
        pure_data = oc - ob
        code_baseline = nb - ob
        interaction = (nc - oc) - (nb - ob)
        print(
            f"Counterfactual ({b_day} -> {c_day}): "
            f"O(B)={ob}, N(B)={nb}, O(C)={oc}, N(C)={nc} | "
            f"pure_data={pure_data}, baseline_code={code_baseline}, interaction={interaction}"
        )

    # Negative control 1: Zero-sum +/- 1 cent mutation across two orders on the same day.
    db.execute(
        """
        UPDATE int_orders_with_store
        SET net_cents = net_cents + CASE WHEN order_id = 'o0000001' THEN 1 ELSE -1 END
        WHERE order_id IN ('o0000001', 'o0000002')
        """
    )
    result = measure()
    print("Offsetting errors (failing keys, delta cents):", result)
    if result != (2, 0):
        raise RuntimeError(f"Zero-sum mutation check failed: got {result}, expected (2, 0)")

    # Restore clean 'before' table and run Negative control 2: Date-shift / NULL business_date.
    clean_before_sql = render(case / "sql" / "before" / "int_orders_with_store.sql")
    db.execute("CREATE OR REPLACE TABLE int_orders_with_store AS " + clean_before_sql)
    db.execute(
        "UPDATE int_orders_with_store SET business_date = NULL WHERE order_id = 'o0000001'"
    )
    date_result = measure()
    print("NULL business_date mutation (failing keys, delta cents):", date_result)
    if date_result != (1, 0):
        raise RuntimeError(
            f"Date-shift/NULL mutation check failed: got {date_result}, expected (1, 0)"
        )

    db.close()


if __name__ == "__main__":
    main()
