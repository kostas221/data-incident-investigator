"""Minimal witness counterexample reducer & dbt v2 native unit_tests YAML generator.

Instead of dumping 400 snapshot rows into a PR, extracts a deterministic 2-to-3 row
minimal witness fixture (1 failing key + 1 preserved control key + optional excluded key),
pseudonymizes free-text columns while keeping join/amount columns intact, and renders
native dbt `unit_tests:` YAML (dict format, compatible with dbt Core 1.8+ & dbt v2 Fusion).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any


def _pseudonymize_value(col: str, val: Any, protected_columns: set[str], salt: str = "") -> Any:
    if val is None or col in protected_columns or not isinstance(val, str):
        return val
    payload = f"{salt}:{col}:{val}" if salt else f"{col}:{val}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    return f"anon_{col}_{digest}"


def minimize_witness_rows(
    *,
    source_rows: Sequence[Mapping[str, Any]],
    business_key: Sequence[str],
    failing_keys: Sequence[tuple[Any, ...]],
    preserve_columns: Sequence[str],
    collision_columns: Sequence[str] = (),
    salt: str = "",
) -> list[dict[str, Any]]:
    """Select 1 failing key (+ minimal colliding peer when needed) and 1 passing control key.

    Rows are ordered deterministically by business key, and non-protected text columns are
    pseudonymized using SHA-256 while keeping join, period, and amount columns intact.
    """
    failing_set = set(failing_keys)
    protected = set(business_key) | set(preserve_columns) | set(collision_columns)

    def key_tuple(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(row[k] for k in business_key)

    sorted_rows = sorted(source_rows, key=lambda r: tuple(str(x) for x in key_tuple(r)))

    chosen_failing: list[Mapping[str, Any]] = []
    chosen_passing: list[Mapping[str, Any]] = []
    target_fail_key: tuple[Any, ...] | None = None
    target_collision_val: tuple[Any, ...] | None = None

    for row in sorted_rows:
        kt = key_tuple(row)
        if kt in failing_set:
            if target_fail_key is None or kt == target_fail_key:
                target_fail_key = kt
                target_collision_val = tuple(row.get(c) for c in collision_columns) if collision_columns else None
                chosen_failing.append(row)
            elif (
                collision_columns
                and target_collision_val is not None
                and tuple(row.get(c) for c in collision_columns) == target_collision_val
                and len(chosen_failing) < 2
            ):
                chosen_failing.append(row)
        elif not chosen_passing:
            chosen_passing.append(row)

    selected = chosen_passing + chosen_failing
    return [
        {k: _pseudonymize_value(k, v, protected, salt=salt) for k, v in row.items()}
        for row in selected
    ]


def _yaml_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (date, datetime)):
        return f"'{val.isoformat()}'"
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def _render_inline_row(row: Mapping[str, Any], columns: Sequence[str]) -> str:
    parts = [f"{col}: {_yaml_scalar(row.get(col))}" for col in columns]
    return "{ " + ", ".join(parts) + " }"


def generate_dbt_unit_test_yaml(
    *,
    test_name: str,
    target_model: str,
    description: str,
    given_inputs: Mapping[str, tuple[Sequence[str], Sequence[Mapping[str, Any]]]],
    expected_columns: Sequence[str],
    expected_rows: Sequence[Mapping[str, Any]],
) -> str:
    """Render a zero-dependency, deterministic dbt `unit_tests:` YAML block."""
    lines = [
        "version: 2",
        "",
        "unit_tests:",
        f"  - name: {test_name}",
        f"    description: {_yaml_scalar(description)}",
        f"    model: {target_model}",
        "    given:",
    ]
    for ref_name, (cols, rows) in given_inputs.items():
        lines.append(f"      - input: ref('{ref_name}')")
        lines.append("        format: dict")
        lines.append("        rows:")
        for row in rows:
            lines.append(f"          - {_render_inline_row(row, cols)}")
    lines.append("    expect:")
    lines.append("      format: dict")
    lines.append("      rows:")
    for row in expected_rows:
        lines.append(f"        - {_render_inline_row(row, expected_columns)}")
    return "\n".join(lines) + "\n"
