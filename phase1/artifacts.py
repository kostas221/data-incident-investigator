"""Read the registered incident and bind its local dbt inputs to a digest lock."""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from contracts import (
    ContractError,
    ProjectSpec,
    case_path,
    cents,
    instant,
    json_object,
    period,
)
from dii_v1_1_kit.attribution import AttributionMode


@dataclass(frozen=True)
class Incident:
    id: str
    baseline_period: date
    current_period: date
    observed_at: datetime
    baseline_cents: int
    current_cents: int
    publication_mode: AttributionMode
    source_available: bool
    artifact_generated_after_alert: bool


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def portable_text(path: Path) -> bytes:
    """Use UTF-8 bytes with LF so a Git checkout's line endings do not alter provenance."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def case_inputs(case_dir: Path, case: dict, spec: ProjectSpec) -> dict[str, Path]:
    deployments = case["deployments"]
    if len(deployments) != 1:
        raise ContractError("The daily additive runner requires exactly one model deployment")
    deployment = deployments[0]
    if deployment["model"] != spec.observed_relation.split(".")[1]:
        raise ContractError("The deployment model differs from the declared model")
    return {
        "snapshot": case_path(case_dir, case["snapshot"]),
        "before_sql": case_path(case_dir, deployment["sql_before"]),
        "after_sql": case_path(case_dir, deployment["sql_after"]),
        "manifest": case_path(case_dir, "artifacts/manifest.json"),
        "run_results": case_path(case_dir, "artifacts/run_results.json"),
    }


def inspect_artifacts(case: dict, spec: ProjectSpec, manifest: dict, runs: dict) -> Incident:
    alert = case["alert"]
    if alert["metric"] != spec.metric or alert["stage"] != spec.metric_relation.split(".")[1]:
        raise ContractError("Alert metric does not match the project contract")
    b, c = period(alert["baseline_period"]), period(alert["current_period"])
    observed = instant(case["observed_at"])
    deployment = instant(case["deployments"][0]["deployed_at"])
    local_day = observed.astimezone(ZoneInfo(spec.timezone)).date()
    if not b < c <= local_day or deployment > observed:
        raise ContractError("Invalid period ordering or deployment after observation")
    baseline, current = cents(alert["baseline_cents"]), cents(alert["observed_cents"])
    if current - baseline != cents(alert["delta_cents"]):
        raise ContractError("Reported KPI values do not match the alert delta")
    mode = AttributionMode(case["publication_mode"])  # Supplied explicitly by caller of analyze().
    if mode == AttributionMode.HISTORICAL_PUBLISHED and deployment.astimezone(ZoneInfo(spec.timezone)).date() <= b:
        raise ContractError("Historical publication requires the prior period to precede deployment day")
    source_available = case["source_control_available"]
    if type(source_available) is not bool:
        raise ContractError("Source availability must be a boolean")

    inv = case["run"]["invocation_id"]
    metadata = runs["metadata"]
    if (not inv or metadata["invocation_id"] != inv
            or manifest.get("metadata", {}).get("invocation_id", inv) != inv):
        raise ContractError("The dbt artifacts do not belong to the case invocation")
    if len({r["unique_id"] for r in runs["results"]}) != len(runs["results"]):
        raise ContractError("Duplicate dbt result identifier")
    statuses = {r["unique_id"]: r["status"] for r in runs["results"]}
    verified = {}
    for value in (spec.observed_relation, spec.metric_relation, *spec.model_inputs):
        schema, name = value.split(".")
        model_id = f"model.{spec.dbt_project}.{name}"
        node = manifest["nodes"].get(model_id)
        if node is None or statuses.get(model_id) != "success":
            raise ContractError(f"No successful dbt execution for {model_id}")
        recorded_name = node["relation_name"].split(".")
        if [piece.strip('"') for piece in recorded_name[-2:]] != [schema, name]:
            raise ContractError(f"Unexpected dbt relation for {model_id}")
        verified[value] = model_id
    if set(manifest["parent_map"][verified[spec.metric_relation]]) != {verified[spec.observed_relation]}:
        raise ContractError("The metric does not depend exclusively on the declared deployment model")
    if set(manifest["parent_map"][verified[spec.observed_relation]]) != {
        verified[value] for value in spec.model_inputs
    }:
        raise ContractError("Deployment lineage differs from its declared inputs")
    generated = instant(metadata["generated_at"])
    if instant(case["run"]["generated_at"]) != generated:
        raise ContractError("dbt artifact generation time differs from the case")
    return Incident(case["case_id"], b, c, observed, baseline, current, mode, source_available,
                    generated > observed)


def lock_entries(case_dir: Path, spec_path: Path, metric_sql: Path) -> dict[str, str]:
    """Record trusted files once. Analyze never regenerates the lock."""
    case_file = case_dir / "case.json"
    case = json_object(case_file.read_bytes())
    spec = ProjectSpec.load(spec_path.read_bytes())
    paths = case_inputs(case_dir, case, spec)
    paths.update(case=case_file, project=spec_path, metric_sql=metric_sql)
    return {
        role: digest(path) if role == "snapshot" else hashlib.sha256(portable_text(path)).hexdigest()
        for role, path in paths.items()
    }


def load_bundle(case_dir: Path, spec_path: Path, metric_sql: Path, lock: dict, scratch: Path):
    def checked_bytes(path, role):
        blob = portable_text(path)
        if hashlib.sha256(blob).hexdigest() != lock.get(role):
            raise ContractError(f"Input hash mismatch: {role}")
        return blob

    case = json_object(checked_bytes(case_dir / "case.json", "case"))
    spec = ProjectSpec.load(checked_bytes(spec_path, "project"))
    paths = case_inputs(case_dir, case, spec)
    if set(lock) != {*paths, "case", "project", "metric_sql"}:
        raise ContractError("Input lock has missing or unexpected roles")
    values = {role: checked_bytes(path, role) for role, path in paths.items() if role != "snapshot"}
    values["metric_sql"] = checked_bytes(metric_sql, "metric_sql")
    # Open only the verified copy. The repository and any original snapshots stay untouched.
    snapshot = scratch / "replay.duckdb"
    shutil.copyfile(paths["snapshot"], snapshot)
    if digest(snapshot) != lock["snapshot"]:
        raise ContractError("Input hash mismatch: snapshot")
    return case, spec, snapshot, values
