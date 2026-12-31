"""Load pinned inputs. No evaluation answers are available to the route runner."""

import json
from dataclasses import dataclass
from pathlib import Path

from contract_attribution import analyze
from contracts import ProjectSpec
from quality.snapshots import CASES, ROOT, materialize
from remediation import fingerprint, logical_snapshot

FROZEN = Path(__file__).with_name("inputs.v2.json")


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    family: str
    spec: ProjectSpec
    report: dict
    input_digest: str


def input_digest(folder):
    case = json.loads((folder / "case.json").read_bytes())
    spec = ProjectSpec.load((folder / "spec.json").read_bytes())
    lock = json.loads((folder / "lock.json").read_bytes())
    # Physical database bytes, invocation IDs and timestamps vary across rebuilds.
    case["run"] = {"dbt_version": case["run"]["dbt_version"]}
    return fingerprint(
        {
            "case": case,
            "tables": logical_snapshot(folder / "snapshot.duckdb", spec),
            "files": {
                k: lock["inputs"][k]
                for k in ("before_sql", "after_sql", "project", "metric_sql")
            },
        }
    )


def load_case(folder, expected):
    spec_path = folder / "spec.json"
    lock = json.loads((folder / "lock.json").read_bytes())
    report = analyze(folder, spec_path, folder / "metric.sql", lock)
    if report["case_id"] != folder.name or input_digest(folder) != expected:
        raise ValueError(f"Frozen input mismatch: {folder.name}")
    spec = ProjectSpec.load(spec_path.read_bytes())
    return EvalCase(folder.name, spec.project_id, spec, report, expected)


def build_held_out_cases():
    frozen = json.loads(FROZEN.read_bytes())
    if set(frozen) != set(CASES) or len(frozen) != 16:
        raise ValueError("Unexpected evaluation cohort")
    materialize()
    return [load_case(ROOT / uid, frozen[uid]) for uid in CASES]


def cases_manifest_sha256(cases):
    return fingerprint({c.case_id: c.input_digest for c in cases})
