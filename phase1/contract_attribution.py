"""Run Phase 03 on a registered additive daily KPI and emit reproducible JSON."""
from __future__ import annotations

import argparse
import json
import re
import tempfile
from dataclasses import asdict
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp

from artifacts import inspect_artifacts, load_bundle, lock_entries
from contracts import ContractError, cents, identifier, json_object, relation
from dii_v1_1_kit.attribution import (
    AttributionMode,
    CounterfactualMatrix,
    compute_counterfactual_attribution,
)
from row_diff import row_diff, same_rows

PROJECT = Path(__file__).resolve().parent
REPO = PROJECT.parent
REF = re.compile(r"""\{\{\s*ref\(\s*(['"])([a-z_][a-z0-9_]*)\1\s*\)\s*\}\}""")
VERSION_ROWS = '"dii_version_rows"'


def select_sql(raw, bindings):
    """Render the declared ref subset and parse a single local SELECT."""
    def resolve(match):
        name = match[2]
        if name not in bindings:
            raise ContractError(f"Unknown dbt ref: {name}")
        return bindings[name]

    sql = REF.sub(resolve, raw.decode("utf-8-sig"))
    parsed = sqlglot.parse(sql, read="duckdb")
    if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
        raise ContractError("The model must be a single SELECT")
    query = parsed[0]
    tables = set()
    for table in query.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise ContractError("Only declared table refs are supported")
        target = table.copy()
        target.set("alias", None)
        tables.add(target.sql(dialect="duckdb", identify=True, comments=False))
    if tables != set(bindings.values()):
        raise ContractError("SQL table references differ from the declared lineage")
    return query.sql(dialect="duckdb", identify=True, comments=False)


def project_rows(db, spec, sql_relation):
    columns = ", ".join(f'"{name}"' for name in (*spec.business_key, spec.period_column, spec.amount_column))
    return db.execute(f"SELECT {columns} FROM {sql_relation}").fetchall()


def daily_metric(db, spec, sql_relation, periods):
    day, amount = (f'"{name}"' for name in (spec.period_column, spec.metric_amount_column))
    actual = db.execute(f"SELECT {day}, {amount} FROM {sql_relation} WHERE {day} IN (?, ?)", periods).fetchall()
    if len({day for day, _ in actual}) != len(actual):
        raise ContractError("Metric must contain one value per business date")
    return {day: cents(value) if value is not None else None for day, value in actual}


def period_totals(rows, periods):
    totals = dict.fromkeys(periods, 0)
    counts = dict.fromkeys(periods, 0)
    for row in rows:
        day, amount = row[-2:]
        if day in totals and amount is not None:
            totals[day] += cents(amount)
            counts[day] += 1
    return {
        day: (totals[day], counts[day]) for day in periods
    }


def replay_versions(db, spec, values, periods):
    refs = {value.split(".")[1]: relation(value) for value in spec.model_inputs}
    downstream = select_sql(values["metric_sql"], {spec.observed_relation.split(".")[1]: VERSION_ROWS})
    outputs = {}
    daily = {}
    for version in ("before", "after"):
        upstream = select_sql(values[f"{version}_sql"], refs)
        db.execute(f"CREATE OR REPLACE TEMP TABLE {VERSION_ROWS} AS {upstream}")
        rows = project_rows(db, spec, VERSION_ROWS)
        metrics = daily_metric(db, spec, f"({downstream}) AS kpi", periods)
        for day, amount in metrics.items():
            totals, count = period_totals(rows, (day,))[day]
            if amount is None and not count:
                continue
            if not count or totals != amount:
                raise ContractError("Downstream KPI is not additive over the declared row amounts")
        outputs[version], daily[version] = rows, metrics
    return outputs, daily


def check_cutoff(db, spec, incident):
    for source, column in ((spec.loaded_relation, spec.loaded_at_column), *spec.additional_load_checks):
        table = relation(source)
        loaded = f'"{identifier(column)}"'
        invalid = db.execute(
            f"SELECT count(*) FROM {table} WHERE {loaded} IS NULL OR {loaded} > ?",
            [incident.observed_at],
        ).fetchone()[0]
        if invalid:
            raise ContractError(f"Snapshot contains rows without a valid loading time at the alert cutoff: {source}")


def source_totals(db, spec, incident, expected):
    if not incident.source_available or spec.source_relation is None:
        return None, "source_control_unavailable"
    schema, table = spec.source_relation.split(".")
    exists = db.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
        [schema, table],
    ).fetchone()[0]
    if not exists:
        return None, "source_control_unavailable"
    table = relation(spec.source_relation)
    day, amount, count, recorded = (f'"{name}"' for name in (
        spec.period_column, spec.metric_amount_column, spec.source_count_column, spec.source_recorded_at_column,
    ))
    periods = (incident.baseline_period, incident.current_period)
    rows = db.execute(
        f"SELECT {day}, {amount}, {count} FROM {table} WHERE {day} IN (?, ?) AND {recorded} <= ?",
        [*periods, incident.observed_at],
    ).fetchall()
    if len(rows) != len(periods) or {row[0] for row in rows} != set(periods):
        return None, "source_control_missing_or_ambiguous_at_cutoff"
    by_day = {d: (amount, count) for d, amount, count in rows}
    if (any(type(value) is not int for row in by_day.values() for value in row)
            or any(row[-2] in periods and row[-1] is None for row in expected)
            or by_day != period_totals(expected, periods)):
        return None, "source_control_does_not_reconcile_to_staging"
    return tuple(by_day[day][0] for day in periods), None


def analyze(case_dir, spec_path, metric_sql, lock):
    if type(lock.get("schema_version")) is not int or lock["schema_version"] != 1:
        raise ContractError("Unsupported input lock version")
    mode = AttributionMode(lock["publication_mode"]).value
    inputs = lock["inputs"]
    with tempfile.TemporaryDirectory(prefix="dii_contract_") as folder:
        case, spec, snapshot, values = load_bundle(case_dir, spec_path, metric_sql, inputs, Path(folder))
        if case.get("publication_mode", mode) != mode:
            raise ContractError("Case and lock specify different publication modes")
        case["publication_mode"] = mode
        incident = inspect_artifacts(case, spec, json_object(values["manifest"]), json_object(values["run_results"]))
        report = {
            "schema_version": 1,
            "project_id": spec.project_id,
            "case_id": incident.id,
            "metric": spec.metric,
            "currency": spec.currency,
            "timezone": spec.timezone,
            "baseline_period": incident.baseline_period.isoformat(),
            "current_period": incident.current_period.isoformat(),
            "observed_at": incident.observed_at.isoformat(),
            "publication_mode": mode,
            "artifact_generated_after_alert": incident.artifact_generated_after_alert,
            "observed_delta_cents": incident.current_cents - incident.baseline_cents,
            "input_sha256": inputs,
        }
        with duckdb.connect(str(snapshot), read_only=True, config={
            "enable_external_access": False, "allow_community_extensions": False,
            "autoload_known_extensions": False, "autoinstall_known_extensions": False,
        }) as db:
            db.execute("SET TimeZone = 'UTC'")
            db.execute("SET lock_configuration = true")
            return measure(db, spec, incident, values, report)


def measure(db, spec, incident, values, report):
    check_cutoff(db, spec, incident)
    b, c = periods = (incident.baseline_period, incident.current_period)
    expected = project_rows(db, spec, relation(spec.expected_relation))
    outputs, daily = replay_versions(db, spec, values, periods)
    before, after = daily["before"], daily["after"]
    stored = daily_metric(db, spec, relation(spec.metric_relation), periods)
    active = project_rows(db, spec, relation(spec.observed_relation))
    differences = list(row_diff(expected, outputs["after"], periods))
    baseline_differences = list(row_diff(expected, outputs["before"], periods))
    report.update(row_diff=[asdict(item) for item in differences], affected_keys_count=len(differences))
    if differences:
        upstream = any(item.reason == "duplicate_expected_key" or (
            item.reason == "null_business_key" and item.expected_count
        ) for item in differences)
        report["first_row_contract_violation"] = spec.expected_relation if upstream else spec.observed_relation
    if baseline_differences:
        report["previous_version_row_diff"] = [asdict(item) for item in baseline_differences]
    report["matrix_cents"] = {
        "old_on_baseline_cents": before.get(b), "new_on_baseline_cents": after.get(b),
        "old_on_current_cents": before.get(c), "new_on_current_cents": after.get(c),
    }
    delta = report["observed_delta_cents"]
    if any(value is None for value in report["matrix_cents"].values()):
        return report | {"verdict": "abstained", "reason": "missing_kpi_period", "effects": [], "residual_cents": delta}
    matrix = CounterfactualMatrix(**report["matrix_cents"])
    attribution = compute_counterfactual_attribution(matrix, incident.publication_mode)
    reported_baseline = before[b] if incident.publication_mode == AttributionMode.HISTORICAL_PUBLISHED else after[b]
    # The current materialized snapshot can recompute historical dates. Validate the stored
    # current number against the alert and every stored point against its active version.
    if (stored.get(c) != incident.current_cents or any(amount != after[day] for day, amount in stored.items())
            or (reported_baseline, after[c]) != (incident.baseline_cents, incident.current_cents)
            or not same_rows(outputs["after"], active, periods)):
        return report | {"verdict": "abstained", "reason": "replay_alert_mismatch", "effects": [], "residual_cents": delta}

    source, source_issue = source_totals(db, spec, incident, expected)
    effects = []
    code = attribution.primary_code_contribution_cents
    if code or (differences and not baseline_differences):
        effects.append({"kind": "pipeline_version_effect", "cents": code})
    if source and not baseline_differences and source[1] != source[0]:
        effects.append({"kind": "source_change", "cents": source[1] - source[0]})
    residual = delta - sum(effect["cents"] for effect in effects)
    issues = [source_issue] if source_issue else []
    if baseline_differences:
        issues.append("previous_model_violates_row_contract")
    if any(d.reason in {"null_business_key", "duplicate_expected_key", "null_amount", "business_date_shifted_or_null"}
           for d in differences):
        issues.append("row_contract_requires_review")
    if residual:
        issues.append("unexplained_residual")
    offsetting = False
    for field in ("baseline_delta_cents", "current_delta_cents"):
        values = [getattr(item, field) for item in differences]
        if values and None not in values and min(values) < 0 < max(values) and sum(values) == 0:
            offsetting = True
    return report | {
        "verdict": "partial" if issues else "complete",
        "issues": issues,
        "attribution": asdict(attribution),
        "source_control_cents": source,
        "effects": effects,
        "residual_cents": residual,
        "offsetting_row_errors_detected": offsetting,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_dir", type=Path)
    parser.add_argument("--spec", type=Path, default=PROJECT / "projects/shop.json")
    parser.add_argument("--metric-sql", type=Path, default=REPO / "dbt_project/models/fct_daily_revenue.sql")
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--lock", type=Path, help="Verify and analyze using an existing reviewed lock")
    operation.add_argument("--write-lock", type=Path, help="Record a lock for trusted inputs before analyzing")
    parser.add_argument("--mode", choices=[mode.value for mode in AttributionMode])
    parser.add_argument("--output", type=Path, help="Write the report as JSON")
    parser.add_argument("--summary", action="store_true", help="Print a short status instead of JSON")
    args = parser.parse_args()
    try:
        if args.write_lock:
            if not args.mode or args.output or args.summary:
                parser.error("--write-lock requires --mode and does not produce a report")
            lock = {"schema_version": 1, "publication_mode": args.mode,
                    "inputs": lock_entries(args.case_dir, args.spec, args.metric_sql)}
            with args.write_lock.open("x", encoding="utf-8") as file:
                file.write(json.dumps(lock, indent=2, sort_keys=True) + "\n")
            return
        if args.mode:
            parser.error("Publication mode comes from the lock during analysis")
        lock = json_object(args.lock.read_bytes())
        report = analyze(args.case_dir, args.spec, args.metric_sql, lock)
        rendered = json.dumps(report, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as file:
                file.write(rendered)
        if args.summary:
            print(f"{report['case_id']}: {report['verdict']}, {report['affected_keys_count']} affected keys, "
                  f"{report['residual_cents']:+} cents unexplained")
        elif not args.output:
            print(rendered, end="")
    except (OSError, ValueError, TypeError, KeyError, duckdb.Error, sqlglot.errors.SqlglotError) as exc:
        parser.exit(2, f"Attribution input rejected: {exc}\n")


if __name__ == "__main__":
    main()
