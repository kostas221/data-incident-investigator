"""C1/C2/C3: Hardened bundle inspection, immutable local project registry, and generic execution.

Allows onboarding a third dbt/DuckDB project strictly through configuration and local artifacts
without adding project-specific Python or TypeScript branches.
"""
from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Iterator

import duckdb

from artifacts import inspect_artifacts, lock_entries, portable_text
from contract_attribution import analyze
from contracts import ContractError, ProjectSpec, case_path, identifier, json_object
from dii_v1_1_kit.contracts_interop import extract_odcs_extensions, odcs_to_project_spec_dict

HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE / "projects" / "registry.json"


def registry_file(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.getenv("DII_REGISTRY_PATH")
    return Path(env) if env else DEFAULT_REGISTRY


@contextmanager
def open_bundle_duckdb(snapshot_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """C3 hardened read-only DuckDB connection for local bundles.

    Disables external access, extension autoload/autoinstall, and locks configuration
    before any query against the bundle executes.
    """
    conn = duckdb.connect(
        str(snapshot_path),
        read_only=True,
        config={
            "enable_external_access": False,
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
        },
    )
    try:
        conn.execute("SET TimeZone = 'UTC'")
        conn.execute("SET lock_configuration = true")
        yield conn
    finally:
        conn.close()


def _load_spec_from_bundle(bundle: Path) -> tuple[ProjectSpec, Path, dict[str, Any]]:
    spec_path = bundle / "spec.json"
    odcs_path = bundle / "contract.odcs.json"
    if spec_path.is_file():
        spec = ProjectSpec.load(portable_text(spec_path))
        return spec, spec_path, {"source": "spec.json", "api_version": "dii/1", "ai_context_inert": []}
    if odcs_path.is_file():
        doc = json_object(portable_text(odcs_path))
        spec_dict = odcs_to_project_spec_dict(doc)
        ext = extract_odcs_extensions(doc)
        spec = ProjectSpec.load(json.dumps(spec_dict).encode("utf-8"))
        return spec, odcs_path, {"source": "contract.odcs.json", **ext}
    raise ContractError("Bundle requires spec.json or contract.odcs.json")


def _digest_lock(lock_map: dict[str, str]) -> str:
    return sha256(json.dumps(lock_map, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def inspect_bundle(bundle_dir: Path | str) -> dict[str, Any]:
    """Validate a local incident bundle without mutating the registry or executing dbt macros."""
    bundle = Path(bundle_dir).resolve()
    issues: list[dict[str, str]] = []

    def add_issue(code: str, message: str, severity: str = "error") -> None:
        issues.append({"code": code, "severity": severity, "message": message})

    if not bundle.is_dir():
        return {
            "compatible": False,
            "bundle_path": str(bundle),
            "issues": [{"code": "missing_bundle_dir", "severity": "error", "message": "Bundle directory not found"}],
        }

    spec: ProjectSpec | None = None
    spec_path: Path | None = None
    contract_meta: dict[str, Any] = {}
    try:
        spec, spec_path, contract_meta = _load_spec_from_bundle(bundle)
    except (ContractError, ValueError, KeyError, json.JSONDecodeError) as exc:
        add_issue("invalid_contract", str(exc))

    case_file = bundle / "case.json"
    metric_file = bundle / "metric.sql"
    for role, path in (("case.json", case_file), ("metric.sql", metric_file)):
        if not path.is_file():
            add_issue("missing_file", f"Missing required file: {role}")

    if issues or spec is None or spec_path is None:
        return {
            "compatible": False,
            "bundle_path": str(bundle),
            "project_id": spec.project_id if spec else None,
            "contract_meta": contract_meta,
            "issues": issues,
            "confirmation_required": None,
        }

    try:
        case = json_object(portable_text(case_file))
        manifest = json_object(portable_text(case_path(bundle, "artifacts/manifest.json")))
        runs = json_object(portable_text(case_path(bundle, "artifacts/run_results.json")))
        incident = inspect_artifacts(case, spec, manifest, runs)
        if incident.publication_mode.value != "historical_published":
            add_issue("unsupported_publication_mode", f"Profile v1 supports historical_published, got {incident.publication_mode.value}")
        snapshot_path = case_path(bundle, case["snapshot"])
        if not snapshot_path.is_file():
            add_issue("missing_snapshot", "Declared snapshot.duckdb not found")
        else:
            # Verify bundle snapshot opens cleanly under locked read-only DuckDB settings.
            with open_bundle_duckdb(snapshot_path) as conn:
                for rel in (spec.expected_relation, spec.observed_relation, spec.metric_relation):
                    schema_name, table_name = rel.split(".")
                    exists = conn.execute(
                        "SELECT count(*) FROM information_schema.tables "
                        "WHERE table_schema = ? AND table_name = ?",
                        [schema_name, table_name],
                    ).fetchone()[0]
                    if not exists:
                        add_issue("missing_relation", f"Relation {rel} not found in snapshot.duckdb")
        if contract_meta.get("source") == "contract.odcs.json":
            # Hash the original ODCS contract while validating lock_entries with materialized ProjectSpec.
            with tempfile.TemporaryDirectory(prefix="dii_odcs_") as tmp:
                tmp_spec = Path(tmp) / "spec.json"
                tmp_spec.write_text(
                    json.dumps(odcs_to_project_spec_dict(json_object(portable_text(spec_path)))),
                    encoding="utf-8",
                )
                locks = lock_entries(bundle, tmp_spec, metric_file)
            locks["project"] = sha256(portable_text(spec_path)).hexdigest()
        else:
            locks = lock_entries(bundle, spec_path, metric_file)
    except (ContractError, ValueError, KeyError, FileNotFoundError, duckdb.Error) as exc:
        add_issue("artifact_validation_failed", str(exc))
        return {
            "compatible": False,
            "bundle_path": str(bundle),
            "project_id": spec.project_id,
            "contract_meta": contract_meta,
            "issues": issues,
            "confirmation_required": None,
        }

    if spec.remediation_policy is None:
        add_issue(
            "no_remediation_policy",
            "No explicit remediation_policy declared; investigation works offline, patch generation is disabled.",
            severity="info",
        )
    if not incident.source_available:
        add_issue(
            "source_control_unavailable",
            "Source control export marked unavailable; runs may complete only as partial/abstained.",
            severity="info",
        )

    has_error = any(i["severity"] == "error" for i in issues)
    digest = _digest_lock(locks)
    return {
        "compatible": not has_error,
        "bundle_path": str(bundle),
        "project_id": spec.project_id,
        "case_id": case["case_id"],
        "dbt_project": spec.dbt_project,
        "metric": spec.metric,
        "currency": spec.currency,
        "observed_at": case["observed_at"],
        "publication_mode": incident.publication_mode.value,
        "digest": digest,
        "has_remediation_policy": spec.remediation_policy is not None,
        "source_control_available": incident.source_available,
        "contract_meta": contract_meta,
        "lock_entries": locks,
        "confirmation_required": {
            "business_key": list(spec.business_key),
            "period_column": spec.period_column,
            "amount_column": spec.amount_column,
            "contract": spec.contract,
            "expected_relation": spec.expected_relation,
            "observed_relation": spec.observed_relation,
            "source_control_available": incident.source_available,
        },
        "alert": {
            k: case["alert"][k]
            for k in ("baseline_period", "current_period", "baseline_cents", "observed_cents")
        },
        "issues": issues,
    }


def _read_registry_doc(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": 1, "projects": {}}
    return json_object(path.read_bytes())


def _write_registry_atomic(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".registry_", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def register_bundle(
    bundle_dir: Path | str,
    *,
    registry_path: Path | str | None = None,
    confirm: bool = False,
    replace: bool = False,
) -> dict[str, Any]:
    """Validate and register an immutable local bundle into the project registry."""
    report = inspect_bundle(bundle_dir)
    if not report["compatible"]:
        raise ContractError(
            "Bundle failed compatibility checks: "
            + "; ".join(i["message"] for i in report["issues"] if i["severity"] == "error")
        )
    if not confirm:
        raise ContractError(
            "Registration requires explicit confirmation (--confirm) of business_key, period, amount, and control."
        )
    pid = identifier(report["project_id"])
    path = registry_file(registry_path)
    doc = _read_registry_doc(path)
    existing = doc["projects"].get(pid)
    if existing is not None and existing["digest"] != report["digest"] and not replace:
        raise ContractError(
            f"Project {pid!r} is already registered with digest {existing['digest'][:12]}; pass replace=True to update."
        )
    entry = {
        "project_id": pid,
        "case_id": report["case_id"],
        "bundle_path": report["bundle_path"],
        "digest": report["digest"],
        "project_version": report["digest"],
        "dbt_project": report["dbt_project"],
        "metric": report["metric"],
        "currency": report["currency"],
        "observed_at": report["observed_at"],
        "publication_mode": report["publication_mode"],
        "has_remediation_policy": report["has_remediation_policy"],
        "source_control_available": report["source_control_available"],
        "confirmation": report["confirmation_required"],
        "contract_source": report["contract_meta"].get("source"),
        "registered_at": datetime.now(UTC).isoformat(),
        **report["alert"],
    }
    doc["projects"][pid] = entry
    _write_registry_atomic(path, doc)
    return entry


def list_registered_external(*, registry_path: Path | str | None = None) -> list[dict[str, Any]]:
    path = registry_file(registry_path)
    doc = _read_registry_doc(path)
    return [doc["projects"][k] for k in sorted(doc.get("projects", {}))]


def list_registry_entries(*, registry_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Return built-in presets plus registered external projects with compatibility metadata."""
    from service_worker import catalog

    items: list[dict[str, Any]] = []
    for built in catalog():
        spec_file = HERE / ("projects/shop.json" if built["preset"] == "shop" else "projects/invoices/project.json")
        spec = ProjectSpec.load(spec_file.read_bytes())
        items.append({
            "project_id": built["project_id"],
            "preset": built["preset"],
            "case_id": built["case_id"],
            "origin": "builtin",
            "compatible": True,
            "metric": built["metric"],
            "currency": built["currency"],
            "project_version": built["project_version"],
            "has_remediation_policy": spec.remediation_policy is not None,
            "source_control_available": True,
            "business_key": list(spec.business_key),
            "period_column": spec.period_column,
            "amount_column": spec.amount_column,
            "contract": spec.contract,
            "issues": [],
        })
    for ext in list_registered_external(registry_path=registry_path):
        items.append({
            "project_id": ext["project_id"],
            "preset": None,
            "case_id": ext["case_id"],
            "origin": "registry",
            "compatible": True,
            "metric": ext["metric"],
            "currency": ext["currency"],
            "project_version": ext["project_version"],
            "has_remediation_policy": ext["has_remediation_policy"],
            "source_control_available": ext["source_control_available"],
            "business_key": ext["confirmation"]["business_key"],
            "period_column": ext["confirmation"]["period_column"],
            "amount_column": ext["confirmation"]["amount_column"],
            "contract": ext["confirmation"]["contract"],
            "issues": [] if ext["has_remediation_policy"] else [
                {"code": "no_remediation_policy", "severity": "info", "message": "Patch generation disabled"}
            ],
        })
    return items


def run_registered_bundle(project_id: str, *, registry_path: Path | str | None = None) -> dict[str, Any]:
    """Run deterministic attribution over a registered external bundle using its pinned digest."""
    pid = identifier(project_id)
    entry = next(
        (item for item in list_registered_external(registry_path=registry_path) if item["project_id"] == pid),
        None,
    )
    if entry is None:
        raise ContractError(f"Unknown registered project_id: {pid!r}")
    bundle = Path(entry["bundle_path"])
    report = inspect_bundle(bundle)
    if not report["compatible"]:
        raise ContractError("Registered bundle failed compatibility checks")
    if report["digest"] != entry["digest"]:
        raise ContractError("Registered bundle digest changed after registration")
    lock = {
        "schema_version": 1,
        "publication_mode": report["publication_mode"],
        "inputs": report["lock_entries"],
    }
    if report["contract_meta"].get("source") == "contract.odcs.json":
        odcs_path = bundle / "contract.odcs.json"
        spec_bytes = json.dumps(odcs_to_project_spec_dict(json_object(portable_text(odcs_path)))).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="dii_odcs_run_") as tmp:
            tmp_spec = Path(tmp) / "spec.json"
            tmp_spec.write_bytes(spec_bytes)
            lock["inputs"] = dict(lock["inputs"], project=sha256(spec_bytes).hexdigest())
            return analyze(bundle, tmp_spec, bundle / "metric.sql", lock)
    return analyze(bundle, bundle / "spec.json", bundle / "metric.sql", lock)
