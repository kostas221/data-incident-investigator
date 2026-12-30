"""Phase 05: Contract-driven singular SQL test & minimal dbt unit_tests.yml generator.

Generates both:
  1. A dbt singular data test (`{{ ref(...) }}`) strictly from a `ProjectSpec`
     (no memorized dates, IDs, or incident totals).
  2. A minimal 2-to-3 row native dbt `unit_tests:` YAML (`format: dict`) with
     deterministic pseudonymization for free-text columns.

Also verifies both generated tests in isolated real dbt executions:
  - Red check on the broken model SQL (singular + unit test both fail)
  - Green check on the fixed model SQL (singular + unit test both pass)
  - Mutation controls on the fixed model:
      * zero-sum +/-1 cent across 2 distinct rows on the same day -> 2 failures, 0 delta
      * NULL period value on 1 row -> 1 failure (no FULL OUTER JOIN double counting)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import shutil
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp as sg_exp

from contract_attribution import select_sql
from contracts import ContractError, ProjectSpec, identifier, json_object, relation
from dii_v1_1_kit.dbt_sandbox import isolated_dbt_env, run_dbt
from dii_v1_1_kit.witness_minimizer import (
    _pseudonymize_value,
    generate_dbt_unit_test_yaml,
    minimize_witness_rows,
)
from verify_case_004 import lock_duckdb_session

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def _short_name(rel: str) -> str:
    return identifier(rel.split(".")[1])


def generate_singular_test_sql(spec: ProjectSpec) -> str:
    """Render a contract-driven dbt singular data test with zero memorized incident values."""
    keys = [identifier(k) for k in spec.business_key]
    period_col = identifier(spec.period_column)
    amount_col = identifier(spec.amount_column)
    expected_ref = _short_name(spec.expected_relation)
    observed_ref = _short_name(spec.observed_relation)

    key_list = ",\n        ".join(keys)
    key_group = ", ".join(keys)
    coalesced_keys = ",\n    ".join(f"coalesce(e.{k}, o.{k}) as {k}" for k in keys)
    join_on = "\n   and ".join(f"e.{k} is not distinct from o.{k}" for k in keys)
    null_key_case = " or ".join(f"coalesce(e.{k}, o.{k}) is null" for k in keys)
    null_key_where = "\n   or ".join(f"e.{k} is null\n   or o.{k} is null" for k in keys)

    return f"""-- Generated contract-driven dbt singular data test for project `{spec.project_id}`.
-- Contract: {spec.contract}
-- Business key: ({key_group}) | Period: {period_col} | Amount: {amount_col}
-- Contains no memorized dates, IDs, or incident totals.
with expected as (
    select
        {key_list},
        count(*) as n,
        min({period_col}) as min_{period_col},
        max({period_col}) as max_{period_col},
        sum({amount_col}) as cents
    from {{{{ ref('{expected_ref}') }}}}
    group by {key_group}
),
observed as (
    select
        {key_list},
        count(*) as n,
        min({period_col}) as min_{period_col},
        max({period_col}) as max_{period_col},
        sum({amount_col}) as cents
    from {{{{ ref('{observed_ref}') }}}}
    group by {key_group}
)
select
    {coalesced_keys},
    e.min_{period_col} as expected_{period_col},
    o.min_{period_col} as observed_{period_col},
    coalesce(e.n, 0) as expected_rows,
    coalesce(o.n, 0) as observed_rows,
    e.cents as expected_cents,
    o.cents as observed_cents,
    coalesce(o.cents, 0) - coalesce(e.cents, 0) as delta_cents,
    case
        when {null_key_case} then 'null_business_key'
        when e.n is null then 'unexpected_extra_row'
        when o.n is null or o.n = 0 then 'missing_row_after_join'
        when e.n != 1 then 'upstream_duplicate_in_expected'
        when o.n > 1 then 'fanout_duplicate_after_join'
        when e.min_{period_col} is null
          or o.min_{period_col} is null
          or e.min_{period_col} is distinct from o.min_{period_col}
          or e.max_{period_col} is distinct from o.max_{period_col} then 'period_shifted_or_null'
        when e.cents is null or o.cents is null then 'null_amount'
        else 'amount_mismatch'
    end as failure_reason
from expected as e
full outer join observed as o
    on {join_on}
where {null_key_where}
   or e.n is distinct from 1
   or o.n is distinct from 1
   or e.min_{period_col} is null
   or o.min_{period_col} is null
   or e.min_{period_col} is distinct from e.max_{period_col}
   or o.min_{period_col} is distinct from o.max_{period_col}
   or e.min_{period_col} is distinct from o.min_{period_col}
   or e.cents is null
   or o.cents is null
   or e.cents is distinct from o.cents
"""


def _extract_referenced_columns(sql: str, aliases: Mapping[str, str], dialect: str = "duckdb") -> dict[str, set[str]]:
    """Use SQLGlot to discover which columns of each aliased table a SELECT reads."""
    tree = sqlglot.parse_one(sql, read=dialect)
    cols: dict[str, set[str]] = {name: set() for name in aliases.values()}
    for col in tree.find_all(sg_exp.Column):
        tbl_alias = col.table
        if tbl_alias in aliases:
            cols[aliases[tbl_alias]].add(col.name)
    return cols


def _extract_table_aliases(sql: str, dialect: str = "duckdb") -> dict[str, str]:
    tree = sqlglot.parse_one(sql, read=dialect)
    aliases: dict[str, str] = {}
    from_clause = tree.args.get("from_")
    if from_clause is not None and isinstance(from_clause.this, sg_exp.Table):
        aliases[from_clause.this.alias_or_name] = from_clause.this.name
    for join_node in tree.args.get("joins", []):
        if isinstance(join_node.this, sg_exp.Table):
            aliases[join_node.this.alias_or_name] = join_node.this.name
    return aliases


def _extract_join_columns(sql: str, dialect: str = "duckdb") -> tuple[str, ...]:
    """Return all column names referenced inside JOIN ... ON predicates."""
    tree = sqlglot.parse_one(sql, read=dialect)
    found: list[str] = []
    for join_node in tree.args.get("joins", []):
        on_expr = join_node.args.get("on")
        if on_expr is not None:
            for col in on_expr.find_all(sg_exp.Column):
                if col.name not in found:
                    found.append(col.name)
    return tuple(found)


def _fetch_dicts(db: duckdb.DuckDBPyConnection, query: str) -> tuple[list[str], list[dict[str, Any]]]:
    cur = db.execute(query)
    columns = [desc[0] for desc in cur.description]
    rows = [dict(zip(columns, vals, strict=True)) for vals in cur.fetchall()]
    return columns, rows


def _create_typed_memory_table(
    db: duckdb.DuckDBPyConnection,
    table_name: str,
    schema_types: list[tuple[str, str]],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    cols_ddl = ", ".join(f'"{name}" {dtype}' for name, dtype in schema_types)
    db.execute(f'CREATE OR REPLACE TABLE "{table_name}" ({cols_ddl})')
    if rows:
        placeholders = ", ".join(["?"] * len(schema_types))
        col_names = [name for name, _ in schema_types]
        db.executemany(
            f'INSERT INTO "{table_name}" VALUES ({placeholders})',
            [[row.get(c) for c in col_names] for row in rows],
        )


def _render_sql_for_memory(sql: str, refs: Mapping[str, str]) -> str:
    """Replace schema-qualified refs with flat in-memory table names."""
    rendered = sql
    for ref_name, qualified in refs.items():
        rendered = rendered.replace(qualified, f'"{ref_name}"')
    return rendered


def build_minimal_unit_test_bundle(
    spec: ProjectSpec,
    snapshot_path: Path,
    *,
    broken_model_sql_path: Path,
    fixed_model_sql_path: Path,
    test_name: str,
    unit_test_name: str | None = None,
    salt: str = "dii-v1",
) -> dict[str, Any]:
    """Build singular SQL test + minimal 2–3 row dbt unit_tests YAML verified against both versions."""
    expected_ref = _short_name(spec.expected_relation)
    observed_ref = _short_name(spec.observed_relation)
    unit_name = unit_test_name or f"unit_{observed_ref}_preserves_contract"
    refs = {value.split(".")[1]: relation(value) for value in spec.model_inputs}

    broken_sql = select_sql(broken_model_sql_path.read_bytes(), refs)
    fixed_sql = select_sql(fixed_model_sql_path.read_bytes(), refs)
    broken_flat = _render_sql_for_memory(broken_sql, refs)
    fixed_flat = _render_sql_for_memory(fixed_sql, refs)

    singular_sql = generate_singular_test_sql(spec)
    singular_flat = singular_sql
    for ref_name in (expected_ref, observed_ref):
        singular_flat = re.sub(
            rf"\{{\{{\s*ref\(\s*'{ref_name}'\s*\)\s*\}}\}}",
            f'"{ref_name}"',
            singular_flat,
        )

    join_cols_fixed = _extract_join_columns(fixed_flat)
    join_cols_broken = _extract_join_columns(broken_flat)
    preserve_cols = set(spec.business_key) | {spec.period_column, spec.amount_column}
    preserve_cols.update(join_cols_fixed)
    preserve_cols.update(join_cols_broken)

    secondary_refs = [name for name in refs if name != expected_ref]
    if len(secondary_refs) != 1:
        raise ContractError("Minimal witness builder supports exactly one secondary input model")
    secondary_ref = secondary_refs[0]

    aliases = _extract_table_aliases(fixed_flat)
    needed_cols = _extract_referenced_columns(fixed_flat, aliases)
    for col_name in (*spec.business_key, spec.period_column, spec.amount_column, *join_cols_fixed, *join_cols_broken):
        needed_cols.setdefault(expected_ref, set()).add(col_name)
    for col_name in (*join_cols_fixed, *join_cols_broken):
        needed_cols.setdefault(secondary_ref, set()).add(col_name)

    with duckdb.connect(":memory:") as db:
        escaped_path = str(snapshot_path.resolve()).replace("'", "''")
        db.execute(f"ATTACH '{escaped_path}' AS src (READ_ONLY)")
        schemas: dict[str, list[tuple[str, str]]] = {}
        full_rows: dict[str, list[dict[str, Any]]] = {}
        for ref_name, qualified in refs.items():
            db.execute(f'CREATE TABLE "{ref_name}" AS SELECT * FROM src.{qualified}')
            desc = db.execute(f'DESCRIBE "{ref_name}"').fetchall()
            schemas[ref_name] = [(row[0], row[1]) for row in desc]
            _, full_rows[ref_name] = _fetch_dicts(db, f'SELECT * FROM "{ref_name}"')
        db.execute("DETACH src")
        lock_duckdb_session(db)

        # Find failing keys by executing the broken SQL against the full snapshot.
        db.execute(f'CREATE OR REPLACE TABLE "{observed_ref}" AS {broken_flat}')
        _fail_cols, fail_rows = _fetch_dicts(db, singular_flat)
        if not fail_rows:
            raise ContractError("Broken model SQL produced zero failures on this snapshot")
        failing_keys = [tuple(r[k] for k in spec.business_key) for r in fail_rows]
        fail_reasons = {r["failure_reason"] for r in fail_rows}

        # Determine collision columns when failure is fanout (e.g. broken join uses subset of composite key).
        collision_cols: tuple[str, ...] = ()
        if "fanout_duplicate_after_join" in fail_reasons:
            collision_cols = tuple(c for c in join_cols_broken if c in spec.business_key)

        # Narrow expected_relation to the columns actually needed by fixed/broken SQL + contract.
        exp_col_order = [c for c, _ in schemas[expected_ref] if c in needed_cols[expected_ref]]
        sec_col_order = [c for c, _ in schemas[secondary_ref] if c in needed_cols[secondary_ref]]
        exp_schema = [(c, t) for c, t in schemas[expected_ref] if c in exp_col_order]
        sec_schema = [(c, t) for c, t in schemas[secondary_ref] if c in sec_col_order]

        exp_projected = [{c: r[c] for c in exp_col_order} for r in full_rows[expected_ref]]
        sec_projected = [{c: r[c] for c in sec_col_order} for r in full_rows[secondary_ref]]

        # Choose passing control rows that actually join cleanly under BOTH broken and fixed SQL
        # so the failure in the minimal witness is strictly isolated to the failing key(s).
        fail_key_set = set(failing_keys)
        sorted_exp = sorted(
            exp_projected,
            key=lambda r: tuple(str(r[k]) for k in spec.business_key),
        )
        passing_candidates = [
            r for r in sorted_exp if tuple(r[k] for k in spec.business_key) not in fail_key_set
        ]
        if not passing_candidates:
            raise ContractError("No passing control row available for minimal witness")

        # Keep passing rows that have matches in the secondary table on all join columns (if any).
        def matches_secondary(row: Mapping[str, Any], sec_rows: Sequence[Mapping[str, Any]]) -> bool:
            if not join_cols_fixed:
                return True
            return any(
                all(row.get(c) == s.get(c) for c in join_cols_fixed if c in row and c in s)
                for s in sec_rows
            )

        best_passing = next(
            (r for r in passing_candidates if matches_secondary(r, sec_projected)),
            passing_candidates[0],
        )
        chosen_exp_pool = [best_passing] + [
            r for r in sorted_exp if tuple(r[k] for k in spec.business_key) in fail_key_set
        ]

        witness_expected = minimize_witness_rows(
            source_rows=chosen_exp_pool,
            business_key=spec.business_key,
            failing_keys=failing_keys,
            preserve_columns=tuple(preserve_cols),
            collision_columns=collision_cols,
            salt=salt,
        )

        # Select only secondary rows referenced by the chosen witness rows (on fixed OR broken join columns).
        match_cols_list = [
            tuple(c for c in join_cols_fixed if c in sec_col_order and c in exp_col_order),
            tuple(c for c in join_cols_broken if c in sec_col_order and c in exp_col_order),
        ]
        chosen_secondary: list[dict[str, Any]] = []
        seen_sec: set[tuple[Any, ...]] = set()
        for s_row in sorted(sec_projected, key=lambda r: tuple(str(r.get(c)) for c in sec_col_order)):
            needed = False
            for mcols in match_cols_list:
                if mcols and any(
                    all(w.get(c) == s_row.get(c) for c in mcols)
                    for w in witness_expected
                ):
                    needed = True
                    break
            if needed:
                sig = tuple(s_row.get(c) for c in sec_col_order)
                if sig not in seen_sec:
                    seen_sec.add(sig)
                    chosen_secondary.append(
                        {c: _pseudonymize_value(c, s_row[c], preserve_cols, salt=salt) for c in sec_col_order}
                    )

        # Verify witness minimality and derive oracle `expect:` rows from the pseudonymized minimal inputs.
        _create_typed_memory_table(db, expected_ref, exp_schema, witness_expected)
        _create_typed_memory_table(db, secondary_ref, sec_schema, chosen_secondary)

        # Fixed oracle check
        db.execute(f'CREATE OR REPLACE TABLE "{observed_ref}" AS {fixed_flat}')
        oracle_cols, oracle_rows = _fetch_dicts(db, f'SELECT * FROM "{observed_ref}"')
        _, fixed_failures = _fetch_dicts(db, singular_flat)
        if fixed_failures:
            raise ContractError(f"Fixed SQL failed contract on minimal witness: {fixed_failures}")

        # Broken reproduction check
        db.execute(f'CREATE OR REPLACE TABLE "{observed_ref}" AS {broken_flat}')
        _, broken_failures = _fetch_dicts(db, singular_flat)
        if not broken_failures:
            raise ContractError("Minimal witness failed to reproduce the bug under the broken SQL")

    order_key = lambda r: tuple(str(r.get(c)) for c in (*spec.business_key, spec.period_column))
    oracle_rows_sorted = sorted(oracle_rows, key=order_key)

    unit_yaml = generate_dbt_unit_test_yaml(
        test_name=unit_name,
        target_model=observed_ref,
        description=(
            f"Minimal {len(witness_expected)}-row witness regression test for {spec.project_id}.{observed_ref} "
            f"(contract: {spec.contract})"
        ),
        given_inputs={
            expected_ref: (exp_col_order, witness_expected),
            secondary_ref: (sec_col_order, chosen_secondary),
        },
        expected_columns=oracle_cols,
        expected_rows=oracle_rows_sorted,
    )

    return {
        "project_id": spec.project_id,
        "test_name": test_name,
        "unit_test_name": unit_name,
        "target_model": observed_ref,
        "singular_sql": singular_sql,
        "unit_test_yaml": unit_yaml,
        "witness_row_count": len(witness_expected),
        "secondary_row_count": len(chosen_secondary),
        "witness_keys": [[r[k] for k in spec.business_key] for r in witness_expected],
        "witness_failure_reasons": sorted({r["failure_reason"] for r in broken_failures}),
        "full_snapshot_failure_count": len(fail_rows),
        "singular_sql_sha256": hashlib.sha256(singular_sql.encode("utf-8")).hexdigest(),
        "unit_test_yaml_sha256": hashlib.sha256(unit_yaml.encode("utf-8")).hexdigest(),
    }


def _run_selected_dbt_test(
    project: Path,
    environment: dict[str, str],
    target: Path,
    select: str,
    *,
    store_failures: bool = False,
) -> dict[str, Any]:
    results_path = target / "run_results.json"
    results_path.unlink(missing_ok=True)
    args = ["test", "--select", select]
    if store_failures:
        args.append("--store-failures")
    exit_code, log = run_dbt(project, environment, *args)
    if not results_path.is_file():
        raise RuntimeError(f"dbt did not produce run_results.json for {select}\n{log}")
    artifact = json_object(results_path.read_bytes())
    results = artifact["results"]
    if len(results) != 1:
        raise RuntimeError(f"Expected 1 dbt test result for {select}, got {len(results)}\n{log}")
    unique_id = results[0]["unique_id"]
    raw_status = results[0]["status"]
    # dbt Fusion 2.0.13 reports failing unit test row-diffs with status="error" and "Test failed: <name>".
    # Only treat that as a valid red test when the unit test actually executed and emitted a row-diff failure
    # (never accept syntax, compilation, or access errors as a red test).
    is_unit_diff_failure = (
        unique_id.startswith("unit_test.")
        and raw_status == "error"
        and exit_code != 0
        and f"Test failed: {select}" in log
        and "row(s) differ." in log
    )
    status = "fail" if is_unit_diff_failure else raw_status
    if status not in {"pass", "fail"} or bool(exit_code) != (status == "fail"):
        raise RuntimeError(f"Unexpected dbt status {raw_status} (exit {exit_code}) for {select}\n{log}")
    return {
        "unique_id": unique_id,
        "status": status,
        "dbt_raw_status": raw_status,
        "failures": results[0]["failures"],
        "dbt_version": artifact["metadata"]["dbt_version"],
    }


def _apply_mutation_controls(
    snapshot: Path,
    spec: ProjectSpec,
) -> tuple[list[tuple[Any, ...]], tuple[Any, ...]]:
    """Mutate two distinct same-period rows by +1/-1 cent, returning their keys and a single key for NULL period."""
    obs_rel = relation(spec.observed_relation)
    keys = [identifier(k) for k in spec.business_key]
    period_col = identifier(spec.period_column)
    amount_col = identifier(spec.amount_column)
    key_select = ", ".join(f'"{k}"' for k in keys)

    with duckdb.connect(str(snapshot)) as db:
        groups = db.execute(
            f"""
            select {period_col}, count(*) as cnt
            from {obs_rel}
            where {period_col} is not null
            group by {period_col}
            having count(*) >= 2
            order by {period_col}
            limit 1
            """
        ).fetchall()
        if not groups:
            raise ContractError("Mutation control requires at least 2 rows sharing a non-null period")
        target_day = groups[0][0]
        sample = db.execute(
            f"""
            select {key_select}
            from {obs_rel}
            where {period_col} = ?
            order by {key_select}
            limit 2
            """,
            [target_day],
        ).fetchall()
        k1, k2 = sample[0], sample[1]
        where_expr = " and ".join(f'"{k}" = ?' for k in keys)
        db.execute(f"update {obs_rel} set {amount_col} = {amount_col} + 1 where {where_expr}", list(k1))
        db.execute(f"update {obs_rel} set {amount_col} = {amount_col} - 1 where {where_expr}", list(k2))
    return [tuple(k1), tuple(k2)], tuple(k1)


def verify_bundle_in_dbt(
    bundle: Mapping[str, Any],
    spec: ProjectSpec,
    *,
    dbt_project_dir: Path,
    snapshot_path: Path,
    broken_model_sql_path: Path,
    fixed_model_sql_path: Path,
    inspect_variant=None,
) -> dict[str, Any]:
    """Run generated singular test AND minimal unit test in isolated real dbt: red, green & mutations."""
    model_name = bundle["target_model"]
    test_name = bundle["test_name"]
    unit_name = bundle["unit_test_name"]
    obs_rel = relation(spec.observed_relation)
    period_col = identifier(spec.period_column)
    keys = [identifier(k) for k in spec.business_key]

    def run_variant(model_sql: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        with isolated_dbt_env() as (tmp, env):
            proj = tmp / "project"
            shutil.copytree(dbt_project_dir, proj, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
            shutil.copyfile(proj / "profiles.yml", tmp / "profiles" / "profiles.yml")
            shutil.copyfile(model_sql, proj / "models" / f"{model_name}.sql")
            (proj / "tests" / f"{test_name}.sql").write_text(bundle["singular_sql"], encoding="utf-8")
            (proj / "models" / f"{unit_name}.yml").write_text(bundle["unit_test_yaml"], encoding="utf-8")
            snap = tmp / snapshot_path.name
            shutil.copyfile(snapshot_path, snap)
            env["DII_DUCKDB_PATH"] = str(snap)

            exit_code, log = run_dbt(proj, env, "run")
            if exit_code:
                raise RuntimeError(f"dbt run failed for {model_sql.name}\n{log}")
            target = tmp / "target"
            singular_res = _run_selected_dbt_test(proj, env, target, test_name, store_failures=True)
            unit_res = _run_selected_dbt_test(proj, env, target, unit_name)
            if inspect_variant:
                inspect_variant(model_sql, snap, proj, env, target, singular_res)
            return singular_res, unit_res

    red_singular, red_unit = run_variant(broken_model_sql_path)
    green_singular, green_unit = run_variant(fixed_model_sql_path)

    if red_singular["status"] != "fail" or red_unit["status"] != "fail":
        raise RuntimeError(f"Red check failed: singular={red_singular}, unit={red_unit}")
    if green_singular["status"] != "pass" or green_unit["status"] != "pass":
        raise RuntimeError(f"Green check failed: singular={green_singular}, unit={green_unit}")

    if inspect_variant:
        repeated = run_variant(broken_model_sql_path)
        if repeated != (red_singular, red_unit):
            raise RuntimeError("Reintroduced JOIN did not reproduce the original failure")

    # Mutation controls on fixed SQL
    with isolated_dbt_env() as (tmp, env):
        proj = tmp / "project"
        shutil.copytree(dbt_project_dir, proj, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
        shutil.copyfile(proj / "profiles.yml", tmp / "profiles" / "profiles.yml")
        shutil.copyfile(fixed_model_sql_path, proj / "models" / f"{model_name}.sql")
        (proj / "tests" / f"{test_name}.sql").write_text(bundle["singular_sql"], encoding="utf-8")
        snap = tmp / snapshot_path.name
        shutil.copyfile(snapshot_path, snap)
        env["DII_DUCKDB_PATH"] = str(snap)

        exit_code, log = run_dbt(proj, env, "run")
        if exit_code:
            raise RuntimeError(f"dbt run failed for mutation control\n{log}")
        target = tmp / "target"

        # 1) Zero-sum +/- 1 cent control
        _, null_key = _apply_mutation_controls(snap, spec)
        mut_zero_sum = _run_selected_dbt_test(proj, env, target, test_name, store_failures=True)
        with duckdb.connect(str(snap), read_only=True) as db:
            zs_rows = db.execute(
                f"select delta_cents, failure_reason from main_dbt_test__audit.{test_name}"
            ).fetchall()
        mut_zero_sum["delta_cents"] = sum(r[0] for r in zs_rows)
        mut_zero_sum["reasons"] = sorted({r[1] for r in zs_rows})
        if mut_zero_sum["status"] != "fail" or mut_zero_sum["failures"] != 2 or mut_zero_sum["delta_cents"] != 0:
            raise RuntimeError(f"Zero-sum mutation control failed: {mut_zero_sum} rows={zs_rows}")

        # 2) NULL period control (must report exactly 1 row, no FULL OUTER JOIN double counting)
        exit_code, log = run_dbt(proj, env, "run", "--select", model_name)
        if exit_code:
            raise RuntimeError(f"dbt re-run failed for NULL period control\n{log}")
        where_expr = " and ".join(f'"{k}" = ?' for k in keys)
        with duckdb.connect(str(snap)) as db:
            db.execute(f"update {obs_rel} set {period_col} = null where {where_expr}", list(null_key))
        mut_null_period = _run_selected_dbt_test(proj, env, target, test_name, store_failures=True)
        with duckdb.connect(str(snap), read_only=True) as db:
            np_rows = db.execute(
                f"select failure_reason from main_dbt_test__audit.{test_name}"
            ).fetchall()
        mut_null_period["reasons"] = sorted({r[0] for r in np_rows})
        if (
            mut_null_period["status"] != "fail"
            or mut_null_period["failures"] != 1
            or mut_null_period["reasons"] != ["period_shifted_or_null"]
        ):
            raise RuntimeError(f"NULL period mutation control failed: {mut_null_period} rows={np_rows}")

    return {
        "red": {"singular": red_singular, "unit": red_unit},
        "green": {"singular": green_singular, "unit": green_unit},
        "mutations": {
            "zero_sum_plus_minus_one_cent": mut_zero_sum,
            "null_period_single_row": mut_null_period,
        },
    }


def make_fresh_shop_snapshot(snapshot_path: Path, seed: int) -> None:
    """Create a brand-new synthetic shop snapshot with fresh IDs, dates, and amounts."""
    rng = random.Random(seed)
    base_day = date(2026, 8, 1) + timedelta(days=rng.randint(1, 90))
    prefix = f"seed{seed}"
    with duckdb.connect(str(snapshot_path), config={"storage_compatibility_version": "v1.4.0"}) as db:
        db.execute("create schema raw")
        db.execute("""
            create table raw.orders (
                order_id varchar, store_id varchar, store_code varchar,
                ordered_at timestamptz, gross_cents bigint, refund_cents bigint, status varchar
            )
        """)
        db.execute("""
            create table raw.stores (
                store_id varchar, store_code varchar, store_name varchar, region varchar
            )
        """)
        db.executemany(
            "insert into raw.stores values (?,?,?,?)",
            [
                (f"st_{prefix}_a", f"CD_{seed}_A", f"Shop Alpha {seed}", f"Attica-{seed}"),
                (f"st_{prefix}_b", f"CD_{seed}_B_OLD", f"Shop Beta {seed}", f"Crete-{seed}"),
            ],
        )
        orders = []
        for idx in range(1, 6):
            gross = rng.randint(2000, 9000)
            orders.append((
                f"ord_{prefix}_{idx:03d}",
                f"st_{prefix}_a",
                f"CD_{seed}_A",
                f"{base_day.isoformat()}T10:0{idx}:00+03:00",
                gross,
                0,
                "completed",
            ))
        # Two orders whose store_code migrated (still matches store_id, fails store_code join!)
        for idx in range(6, 8):
            gross = rng.randint(3000, 12000)
            orders.append((
                f"ord_{prefix}_{idx:03d}",
                f"st_{prefix}_b",
                f"CD_{seed}_B_NEW",
                f"{base_day.isoformat()}T12:0{idx}:00+03:00",
                gross,
                0,
                "completed",
            ))
        db.executemany("insert into raw.orders values (?,?,?,?,?,?,?)", orders)


def make_fresh_invoice_snapshot(snapshot_path: Path, seed: int) -> None:
    """Create a brand-new synthetic invoice snapshot with colliding IDs across two fresh sources."""
    rng = random.Random(seed)
    day = (date(2026, 9, 1) + timedelta(days=rng.randint(1, 60))).isoformat()
    src_a, src_b = f"erp_a_{seed}", f"erp_b_{seed}"
    shared_id = f"F-{seed}-99"
    uniq_id = f"F-{seed}-10"
    amt_shared_a = rng.randint(5000, 20000)
    amt_shared_b = rng.randint(5000, 20000)
    amt_uniq = rng.randint(3000, 15000)
    ts = f"{day}T09:00:00Z"

    with duckdb.connect(str(snapshot_path), config={"storage_compatibility_version": "v1.4.0"}) as db:
        db.execute("create schema raw")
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
        db.executemany(
            "insert into raw.invoice_extract values (?,?,?,?,?,?)",
            [
                (src_a, uniq_id, day, amt_uniq, "posted", ts),
                (src_a, shared_id, day, amt_shared_a, "posted", ts),
                (src_b, shared_id, day, amt_shared_b, "posted", ts),
            ],
        )
        db.executemany(
            "insert into raw.payments values (?,?,?,?,?,?)",
            [
                (src_a, uniq_id, f"p1_{seed}", amt_uniq, "settled", ts),
                (src_a, shared_id, f"p2_{seed}", amt_shared_a // 2, "settled", ts),
                (src_a, shared_id, f"p3_{seed}", amt_shared_a - amt_shared_a // 2, "settled", ts),
                (src_b, shared_id, f"p4_{seed}", amt_shared_b, "settled", ts),
            ],
        )


def export_bundle(bundle: Mapping[str, Any], output_dir: Path) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    sql_path = output_dir / f"{bundle['test_name']}.sql"
    yml_path = output_dir / f"{bundle['unit_test_name']}.yml"
    report_path = output_dir / "generation_report.json"
    sql_path.write_text(bundle["singular_sql"], encoding="utf-8")
    yml_path.write_text(bundle["unit_test_yaml"], encoding="utf-8")
    report = {
        k: v for k, v in bundle.items() if k not in {"singular_sql", "unit_test_yaml"}
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {
        "singular_sql_path": str(sql_path),
        "unit_test_yaml_path": str(yml_path),
        "report_path": str(report_path),
    }


def _materialize_dbt_snapshot(dbt_project_dir: Path, snapshot_path: Path, model_sql_path: Path, model_name: str) -> None:
    """Run dbt in an isolated scratch environment to populate staging/input models in a temp snapshot."""
    with isolated_dbt_env() as (tmp, env):
        proj = tmp / "project"
        shutil.copytree(dbt_project_dir, proj, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
        shutil.copyfile(proj / "profiles.yml", tmp / "profiles" / "profiles.yml")
        shutil.copyfile(model_sql_path, proj / "models" / f"{model_name}.sql")
        env["DII_DUCKDB_PATH"] = str(snapshot_path)
        exit_code, log = run_dbt(proj, env, "run")
        if exit_code:
            raise RuntimeError(f"dbt run failed while preparing temp snapshot\n{log}")


def _preset_config(preset: str, tmp_dir: Path, fresh_seed: int | None) -> tuple[ProjectSpec, Path, Path, Path, Path, str]:
    if preset == "shop":
        spec = ProjectSpec.load((HERE / "projects/shop.json").read_bytes())
        dbt_dir = ROOT / "dbt_project"
        broken = ROOT / "demo/case_004/sql/after/int_orders_with_store.sql"
        fixed = ROOT / "demo/case_004/sql/before/int_orders_with_store.sql"
        if fresh_seed is not None:
            snap = tmp_dir / f"shop_seed_{fresh_seed}.duckdb"
            make_fresh_shop_snapshot(snap, fresh_seed)
            _materialize_dbt_snapshot(dbt_dir, snap, fixed, _short_name(spec.observed_relation))
        else:
            snap = ROOT / "demo/case_004/snapshot.duckdb"
        return spec, dbt_dir, snap, broken, fixed, "assert_generated_store_contract"
    if preset == "invoices-b01":
        inv = HERE / "projects/invoices"
        spec = ProjectSpec.load((inv / "project.json").read_bytes())
        dbt_dir = inv / "dbt"
        broken = inv / "variants/invoice_id_only.sql"
        fixed = inv / "dbt/models/int_invoices_with_payments.sql"
        snap = tmp_dir / f"invoices_b01_{fresh_seed if fresh_seed is not None else 'fixture'}.duckdb"
        if fresh_seed is not None:
            make_fresh_invoice_snapshot(snap, fresh_seed)
        else:
            from invoice_demo import load_snapshot
            fixture = json_object((inv / "fixtures/B01.json").read_bytes())
            load_snapshot(snap, fixture)
        _materialize_dbt_snapshot(dbt_dir, snap, fixed, _short_name(spec.observed_relation))
        return spec, dbt_dir, snap, broken, fixed, "assert_generated_invoice_contract"
    raise ValueError(f"Unknown preset: {preset}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=("shop", "invoices-b01"), required=True)
    parser.add_argument("--fresh-seed", type=int, help="Generate fresh synthetic data instead of using fixture")
    parser.add_argument("--output-dir", type=Path, required=True, help="Directory to export generated tests")
    parser.add_argument("--verify", action="store_true", help="Run red/green/mutation checks in real dbt")
    args = parser.parse_args()

    import tempfile

    with tempfile.TemporaryDirectory(prefix="dii_phase5_") as td:
        spec, dbt_dir, snap, broken, fixed, test_name = _preset_config(args.preset, Path(td), args.fresh_seed)
        bundle = build_minimal_unit_test_bundle(
            spec,
            snap,
            broken_model_sql_path=broken,
            fixed_model_sql_path=fixed,
            test_name=test_name,
        )
        if args.verify:
            bundle["dbt_verification"] = verify_bundle_in_dbt(
                bundle,
                spec,
                dbt_project_dir=dbt_dir,
                snapshot_path=snap,
                broken_model_sql_path=broken,
                fixed_model_sql_path=fixed,
            )
        paths = export_bundle(bundle, args.output_dir)
        summary = {
            "project_id": bundle["project_id"],
            "witness_row_count": bundle["witness_row_count"],
            "witness_keys": bundle["witness_keys"],
            "witness_failure_reasons": bundle["witness_failure_reasons"],
            "exported": paths,
        }
        if "dbt_verification" in bundle:
            ver = bundle["dbt_verification"]
            summary["dbt_verification"] = {
                "red": {k: v["status"] for k, v in ver["red"].items()},
                "green": {k: v["status"] for k, v in ver["green"].items()},
                "mutations": {
                    k: {"status": v["status"], "failures": v["failures"], "reasons": v["reasons"]}
                    for k, v in ver["mutations"].items()
                },
            }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
