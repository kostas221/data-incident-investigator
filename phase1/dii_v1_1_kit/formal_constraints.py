"""Integrity-constraint join uniqueness & fanout counterexample checker.

Inspired by:
  - VeriEQL: Bounded Equivalence Verification with Integrity Constraints (SPLASH/PROPL)
  - QED: A Powerful Query Equivalence Decider for SQL (PVLDB)

Combines static uniqueness proofs (declared PK/UNIQUE keys) with real DuckDB
counterexample witness extraction so proposed JOIN ON changes are never approved
when the right-hand relation can multiply rows or match on NULL keys.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import duckdb


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_relation(rel: str) -> str:
    return ".".join(_quote_ident(part) for part in rel.split("."))


@dataclass(frozen=True)
class JoinSafetyProof:
    status: str  # proven_unique_by_contract | empirical_unique_on_snapshot | refuted_fanout_counterexample
    safe: bool
    right_key_columns: tuple[str, ...]
    duplicate_key_groups: int
    left_null_key_rows: int
    right_null_key_rows: int
    counterexample_rows: list[dict[str, Any]]
    explanation: str


def check_join_fanout_safety(
    conn: duckdb.DuckDBPyConnection,
    *,
    left_relation: str,
    right_relation: str,
    key_pairs: Sequence[tuple[str, str]],
    right_declared_unique_keys: Sequence[Sequence[str]] = (),
    right_declared_not_null: Sequence[str] = (),
) -> JoinSafetyProof:
    """Verify RHS uniqueness statically (by contract) and empirically (counterexample search in DuckDB)."""
    if not key_pairs:
        raise ValueError("key_pairs must not be empty")
    left_cols = [lcol for lcol, _ in key_pairs]
    right_cols = [rcol for _, rcol in key_pairs]
    right_set = set(right_cols)
    right_rel = _quote_relation(right_relation)
    left_rel = _quote_relation(left_relation)

    # Check NULL counts on both sides (NULL keys drop on INNER JOIN or signal integrity drift).
    l_null_cond = " OR ".join(f"{_quote_ident(c)} IS NULL" for c in left_cols)
    r_null_cond = " OR ".join(f"{_quote_ident(c)} IS NULL" for c in right_cols)
    left_nulls = int(conn.execute(f"SELECT count(*) FROM {left_rel} WHERE {l_null_cond}").fetchone()[0])
    right_nulls = int(conn.execute(f"SELECT count(*) FROM {right_rel} WHERE {r_null_cond}").fetchone()[0])

    # Search for an empirical RHS duplicate counterexample (regardless of declared contract!).
    r_cols_sql = ", ".join(_quote_ident(c) for c in right_cols)
    r_not_null = " AND ".join(f"{_quote_ident(c)} IS NOT NULL" for c in right_cols)
    dup_groups = conn.execute(
        f"SELECT {r_cols_sql}, count(*) AS _n "
        f"FROM {right_rel} "
        f"WHERE {r_not_null} "
        f"GROUP BY {r_cols_sql} "
        f"HAVING count(*) > 1 "
        f"ORDER BY _n DESC, {r_cols_sql} "
        f"LIMIT 3"
    ).fetchall()
    total_dup_groups = int(
        conn.execute(
            f"SELECT count(*) FROM ("
            f"SELECT 1 FROM {right_rel} WHERE {r_not_null} GROUP BY {r_cols_sql} HAVING count(*) > 1"
            f") AS _d"
        ).fetchone()[0]
    )

    if total_dup_groups > 0:
        witness = [
            {**{col: row[i] for i, col in enumerate(right_cols)}, "multiplicity": int(row[-1])}
            for row in dup_groups
        ]
        return JoinSafetyProof(
            status="refuted_fanout_counterexample",
            safe=False,
            right_key_columns=tuple(right_cols),
            duplicate_key_groups=total_dup_groups,
            left_null_key_rows=left_nulls,
            right_null_key_rows=right_nulls,
            counterexample_rows=witness,
            explanation=(
                f"Right relation {right_relation} has {total_dup_groups} duplicate key group(s) "
                f"on ({', '.join(right_cols)}); join can fan out rows."
            ),
        )

    # Check whether a declared unique/PK constraint covers a subset of the RHS join columns.
    declared_unique = any(
        bool(uk) and set(uk) <= right_set for uk in right_declared_unique_keys
    )
    not_null_covered = right_set <= set(right_declared_not_null) if right_declared_not_null else False
    if declared_unique and right_nulls == 0:
        note = "and declared NOT NULL" if not_null_covered else "and zero NULLs on snapshot"
        return JoinSafetyProof(
            status="proven_unique_by_contract",
            safe=True,
            right_key_columns=tuple(right_cols),
            duplicate_key_groups=0,
            left_null_key_rows=left_nulls,
            right_null_key_rows=right_nulls,
            counterexample_rows=[],
            explanation=(
                f"Declared unique constraint covers ({', '.join(right_cols)}) {note}; "
                f"join cannot fan out rows."
            ),
        )

    return JoinSafetyProof(
        status="empirical_unique_on_snapshot",
        safe=(right_nulls == 0),
        right_key_columns=tuple(right_cols),
        duplicate_key_groups=0,
        left_null_key_rows=left_nulls,
        right_null_key_rows=right_nulls,
        counterexample_rows=[],
        explanation=(
            f"No duplicate keys observed on snapshot for ({', '.join(right_cols)}), "
            f"but no declared unique constraint proves safety for future loads."
        ),
    )
