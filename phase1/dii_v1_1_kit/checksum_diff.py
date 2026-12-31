"""DuckDB-side bucketed checksum bisection diff (O(k log n) wire/memory transfer).

Grounded in the checksum bisection algorithm popularized by `data-diff`:
  1. Compare order-independent multiset checksums (`count`, `bit_xor(hash)`, `sum(hash::HUGEINT)`,
     `sum(coalesce(amount, 0))`) over the entire relation directly inside DuckDB.
  2. When checksums differ, recursively partition mismatched hash buckets (`hash(key) % fanout^depth`)
     and prune every matching bucket without pulling its rows into Python.
  3. Only fetch the leaf keys inside mismatched buckets, preventing O(n) memory blowups.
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
class ChecksumDiffResult:
    diff_rows: list[dict[str, Any]]
    buckets_checked: int
    buckets_pruned: int
    rounds: int
    rows_scanned_total: int
    leaf_rows_fetched: int


def _row_projection_sql(
    relation: str,
    business_key: Sequence[str],
    period_column: str,
    amount_column: str,
) -> str:
    key_exprs = ", ".join(f"coalesce(cast({_quote_ident(k)} as VARCHAR), '__NULL__')" for k in business_key)
    key_cols = ", ".join(_quote_ident(k) for k in business_key)
    pcol = _quote_ident(period_column)
    acol = _quote_ident(amount_column)
    # Use a collision-resistant tuple payload for DuckDB's 64-bit hash.
    return (
        f"SELECT {key_cols}, "
        f"hash(concat_ws(chr(31), {key_exprs})) AS _khash, "
        f"hash(concat_ws(chr(31), {key_exprs}, "
        f"coalesce(cast({pcol} as VARCHAR), '__NULL__'), "
        f"coalesce(cast({acol} as VARCHAR), '__NULL__'))) AS _rhash, "
        f"cast({pcol} as VARCHAR) AS _period, "
        f"cast({acol} as BIGINT) AS _amount "
        f"FROM {_quote_relation(relation)}"
    )


def _bucket_checksums(
    conn: duckdb.DuckDBPyConnection,
    proj_sql: str,
    *,
    modulus: int,
    parent_modulus: int | None,
    active_buckets: Sequence[int] | None,
) -> dict[int, tuple[int, int, int, int]]:
    where = ""
    if parent_modulus is not None and active_buckets is not None:
        bucket_list = ", ".join(str(int(b)) for b in active_buckets)
        where = f"WHERE (_khash % {parent_modulus}) IN ({bucket_list})"
    sql = (
        f"SELECT (_khash % {modulus}) AS _b, "
        f"count(*)::BIGINT, "
        f"bit_xor(_rhash), "
        f"coalesce(sum(_rhash::HUGEINT), 0), "
        f"coalesce(sum(coalesce(_amount, 0)), 0) "
        f"FROM ({proj_sql}) AS _t {where} GROUP BY 1"
    )
    return {
        int(row[0]): (int(row[1]), int(row[2] or 0), int(row[3]), int(row[4]))
        for row in conn.execute(sql).fetchall()
    }


def _fetch_leaf_rows(
    conn: duckdb.DuckDBPyConnection,
    proj_sql: str,
    business_key: Sequence[str],
    *,
    modulus: int,
    buckets: Sequence[int],
) -> list[tuple[tuple[Any, ...], str | None, int | None]]:
    bucket_list = ", ".join(str(int(b)) for b in buckets)
    key_cols = ", ".join(_quote_ident(k) for k in business_key)
    sql = (
        f"SELECT {key_cols}, _period, _amount "
        f"FROM ({proj_sql}) AS _t "
        f"WHERE (_khash % {modulus}) IN ({bucket_list})"
    )
    klen = len(business_key)
    out: list[tuple[tuple[Any, ...], str | None, int | None]] = []
    for row in conn.execute(sql).fetchall():
        out.append((tuple(row[:klen]), row[klen], row[klen + 1]))
    return out


def _summarize_bucket_rows(
    exp_rows: Sequence[tuple[tuple[Any, ...], str | None, int | None]],
    obs_rows: Sequence[tuple[tuple[Any, ...], str | None, int | None]],
) -> list[dict[str, Any]]:
    from collections import defaultdict

    exp_map: dict[tuple[Any, ...], list[tuple[str | None, int | None]]] = defaultdict(list)
    obs_map: dict[tuple[Any, ...], list[tuple[str | None, int | None]]] = defaultdict(list)
    for k, p, a in exp_rows:
        exp_map[k].append((p, a))
    for k, p, a in obs_rows:
        obs_map[k].append((p, a))

    diffs: list[dict[str, Any]] = []
    for key in sorted(exp_map.keys() | obs_map.keys(), key=lambda t: tuple(str(x) for x in t)):
        e = exp_map.get(key, [])
        o = obs_map.get(key, [])
        e_cnt, o_cnt = len(e), len(o)
        e_amt = sum(a or 0 for _, a in e)
        o_amt = sum(a or 0 for _, a in o)
        e_periods = sorted({p for p, _ in e}, key=lambda x: (x is None, str(x)))
        o_periods = sorted({p for p, _ in o}, key=lambda x: (x is None, str(x)))
        if e_cnt == o_cnt and e_amt == o_amt and e_periods == o_periods:
            continue
        if o_cnt == 0:
            reason = "missing_key"
        elif e_cnt == 0:
            reason = "unexpected_extra_row"
        elif o_cnt > e_cnt:
            reason = "fanout"
        elif e_periods != o_periods or any(p is None for p in o_periods):
            reason = "business_date_shifted_or_null"
        else:
            reason = "amount_mismatch"
        diffs.append({
            "key": list(key),
            "expected_count": e_cnt,
            "observed_count": o_cnt,
            "expected_cents": e_amt,
            "observed_cents": o_amt,
            "delta_cents": o_amt - e_amt,
            "reason": reason,
        })
    return diffs


def checksum_bisect_diff(
    conn: duckdb.DuckDBPyConnection,
    *,
    expected_relation: str,
    observed_relation: str,
    business_key: Sequence[str],
    period_column: str,
    amount_column: str,
    fanout: int = 8,
    max_depth: int = 6,
) -> ChecksumDiffResult:
    """Compare two DuckDB relations via recursive hash-bucket checksum bisection."""
    if fanout < 2 or max_depth < 1 or not business_key:
        raise ValueError("Invalid bisection parameters")
    exp_proj = _row_projection_sql(expected_relation, business_key, period_column, amount_column)
    obs_proj = _row_projection_sql(observed_relation, business_key, period_column, amount_column)

    # Round 0: whole-table checksum fast path (0 rows transferred when equal).
    exp_top = _bucket_checksums(conn, exp_proj, modulus=1, parent_modulus=None, active_buckets=None)
    obs_top = _bucket_checksums(conn, obs_proj, modulus=1, parent_modulus=None, active_buckets=None)
    rows_scanned = (exp_top.get(0, (0, 0, 0, 0))[0]) + (obs_top.get(0, (0, 0, 0, 0))[0])
    if exp_top == obs_top:
        return ChecksumDiffResult(
            diff_rows=[],
            buckets_checked=1,
            buckets_pruned=1,
            rounds=1,
            rows_scanned_total=rows_scanned,
            leaf_rows_fetched=0,
        )

    buckets_checked = 1
    buckets_pruned = 0
    rounds = 1
    active: list[int] = [0]
    parent_mod = 1

    for _depth in range(max_depth):
        modulus = parent_mod * fanout
        exp_b = _bucket_checksums(conn, exp_proj, modulus=modulus, parent_modulus=parent_mod, active_buckets=active)
        obs_b = _bucket_checksums(conn, obs_proj, modulus=modulus, parent_modulus=parent_mod, active_buckets=active)
        rounds += 1
        all_keys = sorted(exp_b.keys() | obs_b.keys())
        next_active: list[int] = []
        for b in all_keys:
            buckets_checked += 1
            if exp_b.get(b) == obs_b.get(b):
                buckets_pruned += 1
            else:
                next_active.append(b)
        active = next_active
        parent_mod = modulus
        if not active:
            break
        # Stop early if remaining mismatched rows are already tiny enough to fetch cleanly.
        est_rows = sum(exp_b.get(b, (0, 0, 0, 0))[0] + obs_b.get(b, (0, 0, 0, 0))[0] for b in active)
        if est_rows <= max(16, len(active) * 2):
            break

    if not active:
        return ChecksumDiffResult(
            diff_rows=[],
            buckets_checked=buckets_checked,
            buckets_pruned=buckets_pruned,
            rounds=rounds,
            rows_scanned_total=rows_scanned,
            leaf_rows_fetched=0,
        )

    exp_leaf = _fetch_leaf_rows(conn, exp_proj, business_key, modulus=parent_mod, buckets=active)
    obs_leaf = _fetch_leaf_rows(conn, obs_proj, business_key, modulus=parent_mod, buckets=active)
    diffs = _summarize_bucket_rows(exp_leaf, obs_leaf)
    return ChecksumDiffResult(
        diff_rows=diffs,
        buckets_checked=buckets_checked,
        buckets_pruned=buckets_pruned,
        rounds=rounds,
        rows_scanned_total=rows_scanned,
        leaf_rows_fetched=len(exp_leaf) + len(obs_leaf),
    )
