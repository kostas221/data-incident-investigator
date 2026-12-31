"""Run the actual remediation sandbox once per rules-route proposal."""

import json
import shutil
import tempfile
from pathlib import Path

from artifacts import digest, portable_text
from contract_attribution import select_sql
from contracts import ContractError, relation
from investigation import investigate
from quality.cases import ROOT, build_held_out_cases
from remediation import locked_replay, propose, stage, transform, validate
from test_generator import build_minimal_unit_test_bundle


def check(case, preset, decision):
    spec = case.spec
    model = spec.observed_relation.split(".")[1] + ".sql"
    inputs = case.report["input_sha256"]
    folder = ROOT / case.case_id
    with tempfile.TemporaryDirectory(prefix="dii_eval_") as scratch:
        root = Path(scratch)
        project, _ = stage(preset, root)
        snapshot = root / "snapshot.duckdb"
        shutil.copyfile(folder / snapshot.name, snapshot)
        if digest(snapshot) != inputs["snapshot"]:
            raise ContractError("Changed snapshot")
        for version in ("before", "after"):
            path = root / (version + ".sql")
            path.write_bytes(portable_text(folder / "sql" / version / model))
            if digest(path) != inputs[version + "_sql"]:
                raise ContractError("Changed SQL")
        reference, broken, patched = (
            root / name for name in ("before.sql", "after.sql", "patched.sql")
        )
        if reference.read_bytes() != (project / "models" / model).read_bytes():
            raise ContractError("Reference differs from reviewed project")
        bindings = {r.split(".")[1]: relation(r) for r in spec.model_inputs}
        data, sql = transform(
            broken.read_bytes(),
            reference.read_bytes(),
            bindings,
            decision["allowed_join_columns"],
        )
        patched.write_bytes(data)
        expected = locked_replay(
            snapshot, spec, sql, select_sql(reference.read_bytes(), bindings)
        )
        bundle = build_minimal_unit_test_bundle(
            spec,
            snapshot,
            broken_model_sql_path=broken,
            fixed_model_sql_path=reference,
            test_name="assert_remediation_contract",
        )
        result = validate(
            project,
            snapshot,
            spec,
            case.report,
            preset,
            bundle,
            broken,
            patched,
            expected,
        )
        checks = result["checks"]
        if (
            checks[1]["cents"] - checks[0]["cents"]
            != decision["predicted_change_cents"]
        ):
            raise ContractError("Incorrect predicted KPI change")
        return {
            "checks": checks,
            "rows": result["full_rows_verified"],
            "snapshot_sha256": inputs["snapshot"],
            "patched_sql_sha256": digest(patched),
        }


def run():
    results = {}
    for case in build_held_out_cases():
        preset = "shop" if case.family == "shop" else "invoices-b01"
        investigation, _ = investigate(case.report, "rules")
        decision = propose(preset, case.spec, case.report, investigation)
        if decision:
            results[case.case_id] = check(case, preset, decision)
    return results


if __name__ == "__main__":
    results = run()
    from quality.oracle import load_labels

    if set(results) != {
        uid for uid, label in load_labels().items() if label.eligible_for_auto_fix
    }:
        raise RuntimeError("Validated proposal set differs from expected scope")
    Path(__file__).with_name("fixes.json").write_text(
        json.dumps(results, indent=2) + "\n"
    )
    print("Validated", sorted(results))
