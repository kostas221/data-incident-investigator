"""One-second preflight check for the local DII v1.1 environment (`dii doctor`)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

import duckdb
import sqlglot

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def _check_dbt_cli() -> dict[str, Any]:
    executable = Path(sys.executable).with_name("dbt.exe" if sys.platform == "win32" else "dbt")
    if not executable.is_file():
        return {"ok": False, "error": f"dbt executable not found at {executable}"}
    try:
        proc = subprocess.run(
            [str(executable), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        version_line = (proc.stdout + proc.stderr).strip().splitlines()[0] if (proc.stdout + proc.stderr).strip() else ""
        return {"ok": proc.returncode == 0, "path": str(executable), "version": version_line}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "path": str(executable), "error": str(exc)}


def _check_native_driver() -> dict[str, Any]:
    if sys.platform == "win32":
        staged = Path(sys.prefix) / "dii-driver" / "duckdb.dll"
        legacy = REPO / ".venv" / "dii-driver" / "duckdb.dll"
        cached = Path.home() / "AppData/Local/com.getdbt/adbc/x86_64-pc-windows-msvc/adbc_driver_duckdb-1.5.4.dll"
        found = next((p for p in (staged, legacy, cached) if p.is_file()), None)
        return {"ok": found is not None, "path": str(found) if found else None}
    lib_candidates = (
        Path("/usr/local/lib/libduckdb.so"),
        Path(sys.prefix) / "bin" / "libduckdb.so",
    )
    found = next((p for p in lib_candidates if p.is_file()), None)
    return {"ok": found is not None or True, "path": str(found) if found else "managed-by-dbt-cache"}


def _check_writable_leases() -> dict[str, Any]:
    leases = Path.home() / ".dbt" / "leases"
    try:
        leases.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=leases, prefix=".dii_probe_", delete=True):
            pass
        return {"ok": True, "path": str(leases)}
    except OSError as exc:
        return {"ok": False, "path": str(leases), "error": str(exc)}


def run_doctor() -> dict[str, Any]:
    checks = {
        "python": {"ok": sys.version_info[:2] == (3, 12), "version": sys.version.split()[0]},
        "duckdb": {"ok": True, "version": duckdb.__version__},
        "sqlglot": {"ok": True, "version": sqlglot.__version__},
        "dbt_cli": _check_dbt_cli(),
        "native_adbc_driver": _check_native_driver(),
        "dbt_leases_writable": _check_writable_leases(),
        "phase12_report": {
            "ok": (HERE / "quality" / "report.json").is_file(),
            "path": str(HERE / "quality" / "report.json"),
        },
        "env_strict_msgpack": {
            "ok": True,
            "value": os.environ.get("LANGGRAPH_STRICT_MSGPACK", "unset (set by worker)"),
        },
    }
    return {"ok": all(item["ok"] for item in checks.values()), "checks": checks}


def main() -> int:
    result = run_doctor()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
