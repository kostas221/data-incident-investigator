"""Offline remediation for two registered replay bases. Never writes to a checkout."""
import argparse
import json
import shutil
import tempfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp

import invoice_demo as invoice
from artifacts import digest, lock_entries, portable_text
from contract_attribution import analyze, select_sql
from contracts import ContractError, ProjectSpec, json_object, relation
from dii_v1_1_kit import patch_join_on_ast, verify_patch_is_join_only
from dii_v1_1_kit.ast_sql_guard import extract_joins
from dii_v1_1_kit.dbt_sandbox import (
    build_duckdb_2_hardening_sql,
    isolated_dbt_env,
    run_dbt,
)
from investigation import investigate
from join_checks import check_model_join, model_join_proof
from test_generator import build_minimal_unit_test_bundle, verify_bundle_in_dbt

HERE = Path(__file__).resolve().parent
PRESETS = ("shop", "invoices-b01")


def _policy_for(spec: ProjectSpec) -> tuple[tuple[str, ...], str, str]:
    policy = spec.remediation_policy
    if policy is None:
        raise ContractError(f"Project {spec.project_id} declares no remediation_policy")
    return (policy.allowed_join_columns, policy.row_diff_reason, policy.singular_failure_reason)


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def stage(preset, root):
    """Only copy reviewed bytes. Unknown hooks, macros and packages cannot enter the project."""
    files = json_object((HERE / "projects/remediation.lock.json").read_bytes())[preset]
    project = root / "dbt"
    base = Path("../dbt_project" if preset == "shop" else "projects/invoices/dbt")
    for name, expected in files.items():
        data = portable_text(HERE / name)
        if sha256(data).hexdigest() != expected:
            raise ContractError(f"Unreviewed project input: {name}")
        path = Path(name)
        if path.is_relative_to(base):
            dest = project / path.relative_to(base)
        else:
            dest = root / path.name
        dest.resolve().relative_to(root.resolve())
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return project, fingerprint(files)


def logical_snapshot(snapshot, spec):
    """Hash schemas and ordered row multisets independently of DuckDB file metadata."""
    tables = {spec.loaded_relation, spec.metric_relation, spec.observed_relation, *spec.model_inputs,
              *(table for table, _ in spec.additional_load_checks)}
    if spec.source_relation:
        tables.add(spec.source_relation)
    result = {}
    with duckdb.connect(str(snapshot), read_only=True, config={"enable_external_access":False}) as db:
        db.execute("SET TimeZone = 'UTC'")
        db.execute("SET lock_configuration = true")
        for table in sorted(tables):
            cursor = db.execute(f"SELECT * FROM {relation(table)} ORDER BY ALL NULLS FIRST")
            schema = [(column[0], str(column[1])) for column in cursor.description]
            rows = sha256()
            for row in cursor.fetchall():
                rows.update(json.dumps(row, default=str, allow_nan=False, separators=(",", ":")).encode() + b"\n")
            result[table] = (schema, rows.hexdigest())
    return fingerprint(result)


def prepare(preset, root, project):
    if preset == "shop":
        case = HERE.parent / "demo/case_004"
        spec_path = root / "shop.json"
        lock = json_object((root / "case_004.lock.json").read_bytes())
        metric = project / "models/fct_daily_revenue.sql"
    else:
        case = root / "case"
        case.mkdir()
        spec_path = root / "project.json"
        metric = project / "models/fct_daily_invoiced.sql"
        fixture = json_object((root / "B01.json").read_bytes())
        snap = case / "snapshot.duckdb"
        invoice.load_snapshot(snap, fixture)
        with isolated_dbt_env() as (tmp, env):
            copy = tmp / "dbt"
            shutil.copytree(project, copy)
            shutil.copyfile(root / "invoice_id_only.sql", copy / "models" / invoice.CORRECT.name)
            shutil.copyfile(copy / "profiles.yml", tmp / "profiles/profiles.yml")
            env["DII_DUCKDB_PATH"] = str(snap)
            code, log = run_dbt(copy, env, "run")
            if code:
                raise RuntimeError(log)
            invoice.capture_case(case, fixture, tmp / "target")
        lock = {"schema_version": 1, "publication_mode": "historical_published",
                    "inputs": lock_entries(case, spec_path, metric)}
    report = analyze(case, spec_path, metric, lock)
    spec = ProjectSpec.load(spec_path.read_bytes())
    model = spec.observed_relation.split(".")[1] + ".sql"
    for version in ("before", "after"):
        data = portable_text(case / "sql" / version / model)
        if sha256(data).hexdigest() != lock["inputs"][version + "_sql"]:
            raise ContractError("Changed model")
        (root / f"{version}.sql").write_bytes(data)
    if (root / "before.sql").read_bytes() != (project / "models" / model).read_bytes():
        raise ContractError("Historical reference differs from reviewed project")
    if preset != "shop" and (root / "after.sql").read_bytes() != (root / "invoice_id_only.sql").read_bytes():
        raise ContractError("Invoice variant changed")
    snapshot = root / "snapshot.duckdb"
    shutil.copyfile(case / "snapshot.duckdb", snapshot)
    if digest(snapshot) != report["input_sha256"]["snapshot"]:
        raise ContractError("Changed snapshot")
    report["logical_snapshot_sha256"] = logical_snapshot(snapshot, spec)
    return spec, report, snapshot


def propose(preset, spec, report, run):
    keys, reason, _ = _policy_for(spec)
    if (report["verdict"] != "complete" or run["verdict"] != "complete"
            or run["case_id"] != report["case_id"] or run["snapshot_sha256"] != report["input_sha256"]["snapshot"]
            or run["residual_cents"] != 0 or report["residual_cents"] != 0
            or report["issues"] or run["conflicts"] or run["unresolved"]
            or run["accepted_effects"] != report["effects"]
            or report.get("first_row_contract_violation") != spec.observed_relation
            or {r["reason"] for r in report["row_diff"]} != {reason}):
        return None
    impact = [e["cents"] for e in run["accepted_effects"] if e["kind"] == "pipeline_version_effect"]
    matrix = report["matrix_cents"]
    if len(impact) != 1 or not impact[0] or impact[0] != matrix["new_on_current_cents"] - matrix["old_on_current_cents"]:
        return None
    return {"change": "restore_key" if len(keys) == 1 else "complete_composite_key",
                "allowed_join_columns": keys, "reason": reason, "predicted_change_cents": -impact[0],
                "evidence_refs": report["input_sha256"], "test_contract": spec.contract,
                "assumptions": [spec.eligible_rows, "Reviewed historical JOIN remains the intended policy"]}


def transform(original, reference, bindings, keys):
    """Replace only the JOIN ON predicate via SQLGlot lexer spans while preserving surrounding dbt bytes."""
    sql = select_sql(original, bindings)
    tree = sqlglot.parse_one(sql, read="duckdb")
    joins = tree.args.get("joins", [])
    if len(joins) != 1 or not isinstance(joins[0].args.get("on"), exp.EQ):
        raise ContractError("Manual review required for this JOIN")
    left = tree.args["from_"].this.alias_or_name
    right = joins[0].this.alias_or_name
    text = original.decode("utf-8")
    try:
        patched_text = patch_join_on_ast(
            text,
            key_pairs=[(k, k) for k in keys],
            left_alias=left,
            target_alias=right,
            dialect="duckdb",
        )
    except ValueError as exc:
        raise ContractError(f"Unsupported source layout: {exc}") from exc
    candidate = patched_text.encode("utf-8")
    compiled = select_sql(candidate, bindings)
    ok, reason = verify_patch_is_join_only(original_sql=sql, patched_sql=compiled, allowed_join_columns=keys)
    if not ok or compiled != select_sql(reference, bindings):
        raise ContractError(f"Manual review required: {reason}, check policy against reference")
    return candidate, compiled


def locked_replay(snapshot, spec, sql, reference):
    with duckdb.connect(":memory:") as db:
        db.execute("ATTACH '" + str(snapshot).replace("'", "''") + "' AS src (READ_ONLY)")
        for name in spec.model_inputs:
            table = relation(name)
            db.execute(f"CREATE TABLE {table} AS SELECT * FROM src.{table}")
        db.execute("DETACH src")
        for stmt in build_duckdb_2_hardening_sql():
            db.execute(stmt)
        expected = Counter(db.execute(reference).fetchall())
        if Counter(db.execute(sql).fetchall()) != expected:
            raise ContractError("Full row replay differs from reference")
        return expected


def validate(project, snapshot, spec, report, preset, bundle, broken, patched, expected, emit=None):
    checks = []
    existing_tests = sorted(path.stem for path in (project / "tests").glob("*.sql"))
    if not existing_tests:
        raise ContractError("Missing existing regression test")
    existing = existing_tests[0]
    failures = Counter((*item["key"], _policy_for(spec)[2], item["current_delta_cents"])
                       for item in report["row_diff"])
    period = report["current_period"]
    cols = ", ".join(spec.business_key)

    def inspect(model, snap, proj, env, target, result):
        red = model == broken
        with duckdb.connect(str(snap), read_only=True) as db:
            total = db.execute(f"select {spec.metric_amount_column} from {relation(spec.metric_relation)} "
                               f"where {spec.period_column} = ?", [period]).fetchall()
            key = "new_on_current_cents" if red else "old_on_current_cents"
            if total != [(report["matrix_cents"][key],)]:
                raise ContractError("Downstream KPI mismatch")
            if red:
                rows = db.execute(f"select {cols}, failure_reason, delta_cents "
                                  f"from main_dbt_test__audit.{bundle['test_name']}").fetchall()
                if Counter(rows) != failures:
                    raise ContractError("Unexpected failing keys, amounts or reasons")
            elif Counter(db.execute(f"select * from {relation(spec.observed_relation)}").fetchall()) != expected:
                raise ContractError("Unexpected model rows")
        if not red:
            code, log = run_dbt(proj, env, "test", "--select", *existing_tests)
            if code:
                raise RuntimeError(log)
            results = json_object((target / "run_results.json").read_bytes())["results"]
            passed_ids = [r["unique_id"] for r in results if r["status"] == "pass"]
            if len(results) != len(existing_tests) or len(passed_ids) != len(existing_tests):
                raise ContractError("Missing existing regression test")
        checks.append({"stage": ("reintroduced" if checks else "red") if red else "green",
                           "cents": total[0][0], "status": result["status"], "dbt_version": result["dbt_version"]})

        if emit:
            emit("sandbox_check", **checks[-1])

    results = verify_bundle_in_dbt(bundle, spec, dbt_project_dir=project, snapshot_path=snapshot,
                                   broken_model_sql_path=broken, fixed_model_sql_path=patched,
                                   inspect_variant=inspect)
    if len({c["dbt_version"] for c in checks}) != 1:
        raise ContractError("Inconsistent dbt versions")
    return dict(results, checks=checks, existing_test=existing, existing_tests=existing_tests,
                full_rows_verified=sum(expected.values()))


_HYBRID_REASONS = {
    "missing_key": "missing",
    "amount_mismatch": "amount",
    "fanout": "fanout",
    "business_date_shifted_or_null": "date",
}


def _format_hybrid_key(parts):
    if (
        parts
        and all(
            isinstance(k, str) and k and "/" not in k and not k.startswith("[")
            for k in parts
        )
    ):
        return "/".join(parts)
    return json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False)


def verified_hybrid(run, evidence):
    """Match the signed-off diagnosis to the complete key set before proposing a JOIN."""
    h = run.get("hybrid", {})
    calc = h.get("calculation", {})
    impact = sum(e["cents"] for e in run["accepted_effects"] if e["kind"] == "pipeline_version_effect")
    source = sum(e["cents"] for e in run["accepted_effects"] if e["kind"] == "source_change")
    if any(row["reason"] not in _HYBRID_REASONS for row in evidence["row_diff"]):
        return False
    expected = Counter((_format_hybrid_key(row["key"]), _HYBRID_REASONS[row["reason"]]) for row in evidence["row_diff"])
    changes = Counter((c["key"], c["reason"]) for c in h.get("changes", []))
    # Only unversioned legacy service reports used the scratch folder name "case".
    # Versioned reports (schema_version >= 2) must match the exact case_id.
    case_matches = (
        (h.get("case") == run["case_id"] or (h.get("schema_version") is None and h.get("case") == "case"))
        and run["case_id"] == evidence["case_id"]
    )
    return (h.get("verified") is True and h.get("verdict") == "complete" and not h.get("issues")
            and case_matches and h.get("snapshot") == run["snapshot_sha256"] == evidence["input_sha256"]["snapshot"]
            and calc.get("impact_cents") == impact and calc.get("source_cents") == source
            and calc.get("residual_cents") == 0 and calc.get("control_status") == "verified"
            and changes == expected and bool(expected))


def remediate(preset, *, parent=None, emit=None):
    with tempfile.TemporaryDirectory(prefix="dii_fix_") as folder:
        root = Path(folder)
        project, project_hash = stage(preset, root)
        spec, report, snapshot = prepare(preset, root, project)
        if parent is None:
            run, _ = investigate(report, "rules")
            evidence = report
        else:
            run, evidence = parent["report"], parent["evidence"]
            # Rebuilt invoice DB files have fresh invocation IDs and physical hashes.
            # Compare logical rows and reviewed inputs before using the original run.
            if (parent["incident"]["preset"] != preset or parent["incident"]["project_version"] != project_hash
                    or any(fingerprint(evidence[k]) != fingerprint(report[k]) for k in (
                        "case_id", "logical_snapshot_sha256", "matrix_cents", "row_diff", "effects",
                        "source_control_cents", "publication_mode", "observed_delta_cents"))
                    or any(evidence["input_sha256"][k] != report["input_sha256"][k]
                           for k in ("project","metric_sql","before_sql","after_sql"))
                    or (parent["options"].get("mode") == "hybrid" and not verified_hybrid(run,evidence))):
                raise ContractError("Investigation and sandbox evidence differ")
        broken, reference, patched = (root / name for name in ("after.sql", "before.sql", "candidate.sql"))
        with duckdb.connect(str(snapshot), read_only=True, config={"enable_external_access": False}) as db:
            deployed = model_join_proof(db, broken.read_bytes(), spec)
        if deployed["status"] == "unknown":
            return {"validation_state": "manual_review", "run_id": run["run_id"],
                    "reason": "join_verification_unavailable"}
        decision = propose(preset, spec, evidence, run)
        if not decision:
            return {"validation_state": "manual_review", "run_id": run["run_id"]}
        if emit:
            emit("remediation_planned", change=decision["change"], cents=decision["predicted_change_cents"])
        bindings = {r.split(".")[1]: relation(r) for r in spec.model_inputs}
        data, sql = transform(broken.read_bytes(), reference.read_bytes(), bindings, decision["allowed_join_columns"])
        with duckdb.connect(str(snapshot), read_only=True, config={"enable_external_access": False}) as db:
            candidate = check_model_join(db, sql, spec)
        if not candidate["safe"]:
            return {"validation_state": "manual_review", "run_id": run["run_id"],
                    "reason": "candidate_join_not_verified"}
        patched.write_bytes(data)
        expected = locked_replay(snapshot, spec, sql, select_sql(reference.read_bytes(), bindings))
        if emit:
            emit("sql_replayed", rows=sum(expected.values()))
        # The independent historical fixture supplies unit expectations before the candidate runs in dbt.
        bundle = build_minimal_unit_test_bundle(spec, snapshot, broken_model_sql_path=broken,
                                               fixed_model_sql_path=reference, test_name="assert_remediation_contract")
        results = validate(project, snapshot, spec, report, preset, bundle, broken, patched, expected, emit=emit)
        red, green, again = results["checks"]
        if ([c["status"] for c in (red, green, again)] != ["fail","pass","fail"]
                or red["cents"] != again["cents"] or green["cents"]-red["cents"] != decision["predicted_change_cents"]):
            raise ContractError("Sandbox failed to confirm the predicted change")
        path = f"models/{bundle['target_model']}.sql"
        diff = "".join(unified_diff(broken.read_text().splitlines(True), patched.read_text().splitlines(True),
                                    fromfile="a/" + path, tofile="b/" + path))
        tests = {f"tests/{bundle['test_name']}.sql": bundle["singular_sql"],
                 f"models/{bundle['unit_test_name']}.yml": bundle["unit_test_yaml"]}
        ast_diff = {"node": "Join.on", "before": extract_joins(select_sql(broken.read_bytes(), bindings))[0].on_predicate_sql,
                    "after": extract_joins(sql)[0].on_predicate_sql}
        proposal = dict(decision, ast_diff=ast_diff, logical_snapshot_sha256=report["logical_snapshot_sha256"],
                        run_id=run["run_id"], case_id=report["case_id"], base_sha=digest(broken),
                        project_hash=project_hash, contract_hash=report["input_sha256"]["project"],
                        patch_hash=sha256(diff.encode()).hexdigest(), test_hash=fingerprint(tests),
                        allowed_paths=[path, *tests], validation_state="awaiting_human_review",
                        red_green_results=results, row_diff=report["row_diff"], sql_diff=diff, tests=tests,
                        expires_at=(datetime.now(UTC) + timedelta(hours=24)).isoformat())
        if parent is not None:
            proposal["source"] = {
                "run_id": parent["id"], "mode": run["mode"], "model": run.get("model"),
                "report_hash": parent["report_hash"], "evidence_hash": parent["evidence_hash"],
                "source_cents": sum(e["cents"] for e in run["accepted_effects"] if e["kind"]=="source_change"),
                "snapshot_sha256": run["snapshot_sha256"],
            }
            proposal["sandbox_snapshot_sha256"] = report["input_sha256"]["snapshot"]
        return dict(proposal, id=fingerprint(proposal))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preset", choices=PRESETS)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    payload = json.dumps(remediate(args.preset), indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(payload)
    else:
        print(payload)
