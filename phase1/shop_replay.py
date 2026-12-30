"""Phase 1 proof builder for the trusted two-period shop fixture only."""
from pathlib import Path

import duckdb

from dii_v1_1_kit import verify_patch_is_join_only
from dii_v1_1_kit.attribution import AttributionMode, CounterfactualMatrix, ReplayProof
from verify_case_004 import lock_duckdb_session, render

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CASE = ROOT / "demo/case_004"
MODEL = "int_orders_with_store"
TEST = ROOT / "dbt_project" / "tests" / "assert_store_join_preserves_orders.sql"


def replay_shop():
    old, new = [render(CASE / "sql" / version / (MODEL + ".sql"))
                for version in ("before", "after")]
    if not verify_patch_is_join_only(original_sql=new, patched_sql=old, allowed_join_columns=["store_id"])[0]:
        raise ValueError("Unapproved model difference")
    with duckdb.connect(":memory:") as db:
        db.execute("ATTACH '" + str(CASE / "snapshot.duckdb").replace("'", "''") + "' AS src (READ_ONLY)")
        for table in ("stg_orders", "stg_stores"):
            db.execute(f"CREATE TABLE {table} AS SELECT * FROM src.main.{table}")
        source = db.sql("SELECT * FROM src.source_control.daily_totals ORDER BY 1").fetchall()
        dashboard = db.sql("SELECT * FROM src.main.fct_daily_revenue ORDER BY 1").fetchall()
        db.execute("DETACH src")
        lock_duckdb_session(db)
        totals = []
        for sql in (old, new):
            db.execute(f"CREATE OR REPLACE TABLE {MODEL} AS " + sql)
            totals.append(db.sql(f"SELECT business_date,sum(net_cents) FROM {MODEL} GROUP BY 1 ORDER BY 1").fetchall())
        failures = db.sql(render(TEST)).fetchall()
    before, after = totals
    if not (dashboard == after and [x[:2] for x in source] == before
            and len(before) == len(after) == 2 and [x[0] for x in before] == [x[0] for x in after]):
        raise ValueError("Mismatched shop replay inputs")
    if (any(x[-1] != "missing_order_after_join" or x[1] != before[1][0] for x in failures)
            or sum(x[-2] for x in failures) != after[1][1] - before[1][1]):
        raise ValueError("Shop join discrepancy does not match replay")
    keys = frozenset(x[0] for x in failures)
    proof = ReplayProof(
        CounterfactualMatrix(before[0][1],after[0][1],before[1][1],after[1][1]),
        AttributionMode.HISTORICAL_PUBLISHED, MODEL, keys,
        frozenset({"version", "rows"}), tuple(x[1] for x in source), frozenset({"source"}))
    delta = dashboard[1][1] - dashboard[0][1]
    return proof, delta, old, new


if __name__ == "__main__":
    proof, delta, _, _ = replay_shop()
    print(f"Observed delta: {delta} cents. Verified missing orders: {len(proof.affected_keys)}")
