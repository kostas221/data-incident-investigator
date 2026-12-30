"""Per-run scratch and environment for trusted projects. Windows dbt may still need writable OS leases."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def isolated_dbt_env(base_env: dict[str, str] | None = None) -> Iterator[tuple[Path, dict[str, str]]]:
    """Create a per-run temporary sandbox for dbt scratch files."""
    with tempfile.TemporaryDirectory(prefix="dii_dbt_run_") as tmp:
        root = Path(tmp)
        home_dir = root / "home"
        profiles_dir = root / "profiles"
        target_dir = root / "target"
        logs_dir = root / "logs"
        for folder in (home_dir, home_dir / ".dbt" / "leases", profiles_dir, target_dir, logs_dir):
            folder.mkdir(parents=True, exist_ok=True)

        source_env = dict(os.environ if base_env is None else base_env)
        # Strip ambient secrets / cloud tokens from isolated validation runner.
        allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL"}
        clean_env = {
            k: v
            for k, v in source_env.items()
            if k.upper() in allowed
        }
        clean_env.update(
            {
                "HOME": str(home_dir), "TEMP": str(root), "TMP": str(root), "TMPDIR": str(root),
                "DBT_DISABLE_VERSION_CHECK": "true",
                "USERPROFILE": str(home_dir),
                "DBT_PROFILES_DIR": str(profiles_dir),
                "DBT_TARGET_PATH": str(target_dir),
                "DBT_LOG_PATH": str(logs_dir),
                "DBT_SEND_ANONYMOUS_USAGE_STATS": "False",
                "DO_NOT_TRACK": "1",
                "LANGGRAPH_STRICT_MSGPACK": "true",
            }
        )
        clean_env["DII_LEG_DEADLINE"] = str(time.monotonic() + 120)
        yield root, clean_env


def run_dbt(project: Path, environment: dict[str, str], *args: str) -> tuple[int, str]:
    remaining = float(environment.get("DII_LEG_DEADLINE", "inf")) - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("dbt validation leg exceeded 120 seconds")
    executable = Path(sys.executable).with_name("dbt.exe" if sys.platform == "win32" else "dbt")
    result = subprocess.run(
        [str(executable), *args, "--no-version-check"], cwd=project, env=environment,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=min(remaining, 120), check=False,
    )
    return result.returncode, result.stdout + result.stderr


def build_duckdb_2_hardening_sql(*, memory_limit: str = "512MB", threads: int = 2) -> list[str]:
    """Return DuckDB 2.0+ one-way security lock statements after loading read-only tables.

    Once `SET lock_configuration = true` executes, no subsequent SQL statement in the
    session can re-enable external file/network access or load community extensions.
    """
    if threads < 1 or threads > 32:
        raise ValueError("threads must be between 1 and 32")
    if not memory_limit.endswith(("MB", "GB", "MiB", "GiB")):
        raise ValueError("Invalid memory_limit unit")

    return [
        "SET allow_community_extensions = false",
        "SET autoinstall_known_extensions = false",
        "SET autoload_known_extensions = false",
        "SET enable_external_access = false",
        f"SET memory_limit = '{memory_limit}'",
        f"SET threads = {threads}",
        "SET lock_configuration = true",
    ]
