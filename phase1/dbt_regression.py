"""Run the Phase 02 checks against the trusted case_004 demo with dbt."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

import duckdb

from dii_v1_1_kit import isolated_dbt_env
from dii_v1_1_kit.dbt_sandbox import run_dbt
from shop_replay import CASE, MODEL, ROOT, TEST, replay_shop

SNAPSHOT = CASE / "snapshot.duckdb"
MUTATIONS = {"o0000001": 1, "o0000002": -1}


def verify_test(project, environment, target, snapshot, expected_deltas, reason):
    results_path = target / "run_results.json"
    # A previous dbt run must never be mistaken for this invocation's results.
    results_path.unlink(missing_ok=True)
    exit_code, log = run_dbt(project, environment, "test", "--select", TEST.stem, "--store-failures")
    expected = "fail" if expected_deltas else "pass"
    if bool(exit_code) != bool(expected_deltas) or not results_path.is_file():
        raise RuntimeError(f"Expected dbt test status {expected}, got exit code {exit_code}\n{log}")
    artifact = json.loads(results_path.read_text(encoding="utf-8"))
    results = artifact["results"]
    if len(results) != 1:
        raise RuntimeError(f"Expected exactly one selected test\n{log}")
    result = results[0]
    if (result["unique_id"] != f"test.dii.{TEST.stem}"
            or result["status"] != expected or result["failures"] != len(expected_deltas)):
        raise RuntimeError(f"Unexpected dbt result {result}\n{log}")

    with duckdb.connect(str(snapshot), read_only=True) as db:
        rows = db.execute(
            """select order_id, delta_cents, failure_reason
               from main_dbt_test__audit.assert_store_join_preserves_orders order by order_id"""
        ).fetchall()

    actual = {key: cents for key, cents, _ in rows}
    if (len(rows) != len(expected_deltas)
            or actual.keys() != expected_deltas.keys()
            or any(cents is not None and actual[key] != cents for key, cents in expected_deltas.items())
            or any(row_reason != reason for _, _, row_reason in rows)):
        raise RuntimeError(f"Unexpected persisted failure rows: {rows}")
    return {
        "dbt_version": artifact["metadata"]["dbt_version"],
        "dbt_test": result["unique_id"],
        "status": result["status"],
        "failure_count": result["failures"],
        "delta_cents": sum(actual.values()),
        "failures": [{"order_id": key, "delta_cents": cents, "reason": why} for key, cents, why in rows],
    }


def exercise_version(version, expected_deltas, reason, *, mutate=False):
    with isolated_dbt_env() as (tmp, environment):
        project = tmp / "project"
        shutil.copytree(ROOT / "dbt_project", project, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
        shutil.copyfile(project / "profiles.yml", tmp / "profiles" / "profiles.yml")
        shutil.copy(CASE / "sql" / version / f"{MODEL}.sql", project / "models")
        snapshot = tmp / SNAPSHOT.name
        shutil.copyfile(SNAPSHOT, snapshot)
        environment["DII_DUCKDB_PATH"] = str(snapshot)

        exit_code, log = run_dbt(project, environment, "run")
        if exit_code:
            raise RuntimeError(f"dbt run failed for {version}\n{log}")
        if mutate:
            apply_offsetting_amounts(snapshot)
        return verify_test(project, environment, tmp / "target", snapshot, expected_deltas, reason)


def apply_offsetting_amounts(snapshot):
    with duckdb.connect(str(snapshot)) as db:
        rows = db.execute(
            "select order_id, business_date from main.int_orders_with_store where order_id in (?, ?)",
            list(MUTATIONS),
        ).fetchall()
        if len(rows) != len(MUTATIONS) or len({day for _, day in rows}) != 1 or rows[0][1] is None:
            raise RuntimeError("The offsetting changes require two distinct orders on the same day")
        for key, cents in MUTATIONS.items():
            db.execute("update main.int_orders_with_store set net_cents = net_cents + ? where order_id = ?",
                       [cents, key])


def verify_case():
    snapshot_hash = hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest()
    proof, _, _, _ = replay_shop()
    broken = exercise_version("after", dict.fromkeys(proof.affected_keys), "missing_order_after_join")
    fixed = exercise_version("before", {}, None)
    offset = exercise_version("before", MUTATIONS, "amount_mismatch", mutate=True)
    if (broken["failure_count"], broken["delta_cents"]) != (60, -1_100_000):
        raise RuntimeError("The broken join did not reproduce the documented incident")
    if offset["delta_cents"] != 0:
        raise RuntimeError("The offsetting amounts should leave the total unchanged")
    if hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest() != snapshot_hash:
        raise RuntimeError("The source demo snapshot changed during verification")
    return {
        "case_id": CASE.name,
        "snapshot_sha256": snapshot_hash,
        "test_sql_sha256": hashlib.sha256(TEST.read_bytes()).hexdigest(),
        "broken_join": broken,
        "corrected_join": fixed,
        "offsetting_amounts": offset,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write structured evidence to this JSON file.")
    args = parser.parse_args()
    evidence = verify_case()
    for name in ("broken_join", "corrected_join", "offsetting_amounts"):
        result = evidence[name]
        print(f"{name}: {result['status']}; {result['failure_count']} failures; {result['delta_cents']:+} cents")
    if args.output:
        args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
