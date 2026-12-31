"""Build the independent invoice fixtures with dbt and run the shared KPI analyzer."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import duckdb

from artifacts import lock_entries
from contract_attribution import analyze
from contracts import json_object
from dii_v1_1_kit.dbt_sandbox import isolated_dbt_env, run_dbt

INVOICES = Path(__file__).resolve().parent / "projects/invoices"
DBT = INVOICES / "dbt"
MODEL = "int_invoices_with_payments"
TEST = "assert_invoice_composite_join_preserves_grain"
METRIC = "fct_daily_invoiced"
CORRECT = DBT / "models" / f"{MODEL}.sql"
BROKEN = INVOICES / "variants/invoice_id_only.sql"
SPEC = INVOICES / "project.json"
KPI = DBT / "models" / f"{METRIC}.sql"


def load_snapshot(snapshot, fixture):
    with duckdb.connect(str(snapshot), config={"storage_compatibility_version": "v1.4.0"}) as db:
        db.execute("create schema raw")
        db.execute("create schema reconciliation")
        db.execute("""
            create table raw.invoice_extract (
                source_relation varchar, invoice_id varchar, invoice_date date,
                invoice_cents bigint, invoice_status varchar, ingested_at timestamptz
            )
        """)
        db.execute("""
            create table raw.payments (
                source_relation varchar, invoice_id varchar, payment_id varchar,
                payment_cents bigint, payment_status varchar, ingested_at timestamptz
            )
        """)
        db.execute("""
            create table reconciliation.daily_invoice_control (
                invoice_date date, invoiced_cents bigint, invoice_count bigint, available_at timestamptz
            )
        """)
        db.executemany("insert into raw.invoice_extract values (?,?,?,?,?,?)", fixture["invoices"])
        db.executemany("insert into raw.payments values (?,?,?,?,?,?)", fixture["payments"])
        if fixture["control"]:
            db.executemany("insert into reconciliation.daily_invoice_control values (?,?,?,?)", fixture["control"])


def capture_case(case_dir, fixture, target):
    artifacts = case_dir / "artifacts"
    artifacts.mkdir()
    for name in ("manifest.json", "run_results.json"):
        shutil.copyfile(target / name, artifacts / name)
    for version, model in (("before", CORRECT), ("after", BROKEN)):
        folder = case_dir / "sql" / version
        folder.mkdir(parents=True)
        shutil.copyfile(model, folder / f"{MODEL}.sql")
    meta = json_object((artifacts / "run_results.json").read_bytes())["metadata"]
    case = {
        "case_id": fixture["case_id"],
        "alert": {
            "metric": "daily_invoiced_cents", "stage": METRIC,
            "baseline_period": fixture["baseline_period"], "current_period": fixture["current_period"],
            "baseline_cents": fixture["baseline_cents"], "observed_cents": fixture["observed_cents"],
            "delta_cents": fixture["observed_cents"] - fixture["baseline_cents"],
        },
        "observed_at": fixture["observed_at"],
        "snapshot": "snapshot.duckdb",
        "run": {"invocation_id": meta["invocation_id"], "generated_at": meta["generated_at"]},
        "deployments": [{
            "model": MODEL, "deployed_at": fixture["deployed_at"],
            "sql_before": f"sql/before/{MODEL}.sql", "sql_after": f"sql/after/{MODEL}.sql",
        }],
        "source_control_available": True,
    }
    (case_dir / "case.json").write_text(json.dumps(case, indent=2) + "\n", encoding="utf-8")


def native_test(project, environment, target, snapshot):
    results = target / "run_results.json"
    results.unlink()
    exit_code, log = run_dbt(project, environment, "test", "--select", TEST, "--store-failures")
    if not results.is_file():
        raise RuntimeError(f"dbt did not produce an invoice test result\n{log}")
    artifact = json_object(results.read_bytes())
    checks = artifact["results"]
    if (len(checks) != 1 or checks[0]["unique_id"] != f"test.invoice_reconciliation.{TEST}"
            or checks[0]["status"] not in {"pass", "fail"}
            or bool(exit_code) != (checks[0]["status"] == "fail")):
        raise RuntimeError(f"Invalid native test outcome\n{log}")
    with duckdb.connect(str(snapshot), read_only=True) as db:
        records = db.execute(
            f"""select source_relation, invoice_id, expected_rows, observed_rows, delta_cents, failure_reason
                from main_dbt_test__audit.{TEST}
                order by source_relation, invoice_id"""
        ).fetchall()
        payment_rows = db.execute(
            f"""select source_relation, invoice_id, settled_payment_count, settled_payment_cents
                from main.{MODEL}
                order by source_relation, invoice_id, settled_payment_count, settled_payment_cents"""
        ).fetchall()
        totals = db.execute(
            f"select invoice_date, invoiced_cents from main.{METRIC} order by invoice_date"
        ).fetchall()
    if checks[0]["failures"] != len(records):
        raise RuntimeError(f"Failure count does not match invoice audit rows\n{log}")
    return {
        "dbt_version": artifact["metadata"]["dbt_version"],
        "status": checks[0]["status"],
        "daily_invoiced_cents": {day.isoformat(): cents for day, cents in totals},
        "failures": [
            {"key": [src, invoice], "expected_rows": expected, "observed_rows": observed,
             "delta_cents": cents, "reason": reason}
            for src, invoice, expected, observed, cents, reason in records
        ],
        "enriched_payments": [
            {"key": [src, invoice], "settled_payment_count": count, "settled_payment_cents": cents}
            for src, invoice, count, cents in payment_rows
        ],
    }


def exercise_version(fixture, model_sql, *, attribute=False):
    with isolated_dbt_env() as (tmp, environment):
        project = tmp / "dbt"
        shutil.copytree(DBT, project, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
        shutil.copyfile(project / "profiles.yml", tmp / "profiles/profiles.yml")
        shutil.copyfile(model_sql, project / "models" / f"{MODEL}.sql")
        case = tmp / "case"
        case.mkdir()
        snapshot = case / "snapshot.duckdb"
        load_snapshot(snapshot, fixture)
        environment["DII_DUCKDB_PATH"] = str(snapshot)

        exit_code, log = run_dbt(project, environment, "run")
        if exit_code:
            raise RuntimeError(f"dbt could not build the invoice fixture\n{log}")
        target = tmp / "target"
        result = {}
        if attribute:
            capture_case(case, fixture, target)
            lock = {
                "schema_version": 1,
                "publication_mode": "historical_published",
                "inputs": lock_entries(case, SPEC, KPI),
            }
            result["attribution"] = analyze(case, SPEC, KPI, lock)
        result["dbt_test"] = native_test(project, environment, target, snapshot)
        return result


def run_fixture(fixture):
    return {
        "case_id": fixture["case_id"],
        "invoice_id_only": exercise_version(fixture, BROKEN, attribute=True),
        "composite_join": exercise_version(fixture, CORRECT),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    fixtures = {path.stem: path for path in sorted((INVOICES / "fixtures").glob("*.json"))}
    parser.add_argument("--scenario", action="append", choices=fixtures, help="Defaults to all fixtures")
    parser.add_argument("--output", type=Path, help="Write results to a new JSON file")
    args = parser.parse_args()
    reports = [run_fixture(json_object(fixtures[key].read_bytes())) for key in args.scenario or fixtures]
    rendered = json.dumps(reports, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            file.write(rendered)
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
