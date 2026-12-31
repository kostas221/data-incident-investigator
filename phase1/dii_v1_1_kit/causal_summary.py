"""Summarized causal explanations & actionable Qr-Hints over failing data slices.

Grounded in:
  - "Summarized Causal Explanations For Aggregate Views" (Youngmann et al., SIGMOD 2024)
  - "Qr-Hint: Actionable Hints Towards Correcting Wrong SQL Queries" (Hu et al., SIGMOD 2024)
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CausalPredicate:
    column: str
    operator: str
    value: str
    affected_count: int
    total_matching: int
    precision: float
    recall: float
    f1: float


@dataclass(frozen=True)
class QrHint:
    code: str
    mechanism: str
    action: str
    evidence: str


@dataclass(frozen=True)
class CausalSummary:
    total_rows: int
    failing_rows: int
    predicates: list[CausalPredicate]
    hints: list[QrHint]


def _f1(precision: float, recall: float) -> float:
    return (2.0 * precision * recall / (precision + recall)) if (precision + recall) else 0.0


def _longest_common_prefix(values: Sequence[str]) -> str:
    if not values:
        return ""
    prefix = values[0]
    for v in values[1:]:
        limit = min(len(prefix), len(v))
        i = 0
        while i < limit and prefix[i] == v[i]:
            i += 1
        prefix = prefix[:i]
        if not prefix:
            return ""
    return prefix


def summarize_failing_slice(
    rows: Sequence[Mapping[str, Any]],
    *,
    business_key: Sequence[str],
    failing_keys: Sequence[tuple[Any, ...]],
    excluded_columns: Sequence[str] = (),
    max_predicates: int = 5,
) -> CausalSummary:
    """Rank exact equality and common-prefix predicates explaining a failing row slice."""
    fail_set = {tuple(k) for k in failing_keys}
    excluded = set(excluded_columns) | set(business_key)
    total_rows = len(rows)
    if not rows or not fail_set:
        return CausalSummary(total_rows=total_rows, failing_rows=0, predicates=[], hints=[])

    failing_rows: list[Mapping[str, Any]] = []
    val_total: dict[str, Counter[str]] = defaultdict(Counter)
    val_fail: dict[str, Counter[str]] = defaultdict(Counter)
    columns: list[str] = [c for c in rows[0].keys() if c not in excluded]

    for row in rows:
        kt = tuple(row.get(k) for k in business_key)
        is_fail = kt in fail_set
        if is_fail:
            failing_rows.append(row)
        for col in columns:
            val = row.get(col)
            if val is None:
                token = "__NULL__"
            else:
                token = str(val)
            val_total[col][token] += 1
            if is_fail:
                val_fail[col][token] += 1

    n_fail = len(failing_rows)
    if n_fail == 0:
        return CausalSummary(total_rows=total_rows, failing_rows=0, predicates=[], hints=[])

    candidates: list[CausalPredicate] = []
    for col in columns:
        # 1. Exact attribute equality predicates.
        for token, hit_cnt in val_fail[col].items():
            tot_cnt = val_total[col][token]
            prec = hit_cnt / tot_cnt
            rec = hit_cnt / n_fail
            if prec >= 0.5 and rec >= 0.2:
                op = "IS NULL" if token == "__NULL__" else "="
                candidates.append(
                    CausalPredicate(
                        column=col,
                        operator=op,
                        value="" if token == "__NULL__" else token,
                        affected_count=hit_cnt,
                        total_matching=tot_cnt,
                        precision=round(prec, 4),
                        recall=round(rec, 4),
                        f1=round(_f1(prec, rec), 4),
                    )
                )
        # 2. Common string prefix predicate (e.g. store_code LIKE 'GR-1%').
        fail_strs = [str(r[col]) for r in failing_rows if isinstance(r.get(col), str) and r[col]]
        if len(fail_strs) == n_fail and len(set(fail_strs)) > 1:
            prefix = _longest_common_prefix(fail_strs)
            if len(prefix) >= 2:
                # Only emit prefix if it narrows down the full table (not shared by all rows).
                tot_match = sum(1 for r in rows if isinstance(r.get(col), str) and r[col].startswith(prefix))
                if tot_match < total_rows:
                    prec = n_fail / tot_match
                    candidates.append(
                        CausalPredicate(
                            column=col,
                            operator="LIKE",
                            value=f"{prefix}%",
                            affected_count=n_fail,
                            total_matching=tot_match,
                            precision=round(prec, 4),
                            recall=1.0,
                            f1=round(_f1(prec, 1.0), 4),
                        )
                    )

    candidates.sort(key=lambda p: (-p.f1, -p.precision, -p.recall, p.column, p.operator, p.value))
    return CausalSummary(
        total_rows=total_rows,
        failing_rows=n_fail,
        predicates=candidates[:max_predicates],
        hints=[],
    )


def build_qr_hints(
    *,
    reason_counts: Mapping[str, int],
    collapse_findings: Sequence[Any] = (),
    causal_predicates: Sequence[CausalPredicate] = (),
) -> list[QrHint]:
    """Generate structured, non-speculative actionable hints (Qr-Hint style)."""
    hints: list[QrHint] = []
    top_slice = ""
    if causal_predicates:
        p = causal_predicates[0]
        cond = f"{p.column} IS NULL" if p.operator == "IS NULL" else f"{p.column} {p.operator} '{p.value}'"
        top_slice = f" (slice: {cond}, precision={p.precision:.0%}, recall={p.recall:.0%})"

    for finding in collapse_findings:
        hints.append(
            QrHint(
                code="move_outer_filter_to_on",
                mechanism=finding.mechanism,
                action=(
                    f"Move predicate `{finding.predicate_sql}` from WHERE into the JOIN ON clause, "
                    f"or explicitly preserve NULLs with `OR {finding.alias}.<key> IS NULL`."
                ),
                evidence=f"Outer join on alias `{finding.alias}` collapsed by WHERE filter.",
            )
        )
    if reason_counts.get("upstream_duplicate_in_expected", 0) > 0:
        cnt = reason_counts["upstream_duplicate_in_expected"]
        hints.append(
            QrHint(
                code="deduplicate_upstream_source",
                mechanism="upstream_duplicate_in_expected",
                action="Do NOT patch the downstream JOIN. Fix duplicate ingestion/loading on the declared business key upstream.",
                evidence=f"{cnt} key(s) already duplicated inside the expected relation{top_slice}.",
            )
        )
    if reason_counts.get("fanout", 0) > 0 or reason_counts.get("fanout_duplicate_after_join", 0) > 0:
        cnt = reason_counts.get("fanout", 0) + reason_counts.get("fanout_duplicate_after_join", 0)
        hints.append(
            QrHint(
                code="enforce_composite_join_key",
                mechanism="fanout",
                action="Verify RHS uniqueness on the join key and complete the composite JOIN ON predicate.",
                evidence=f"{cnt} key(s) multiplied after join{top_slice}.",
            )
        )
    if reason_counts.get("missing_key", 0) > 0 or reason_counts.get("missing_row_after_join", 0) > 0:
        cnt = reason_counts.get("missing_key", 0) + reason_counts.get("missing_row_after_join", 0)
        hints.append(
            QrHint(
                code="check_join_key_alignment",
                mechanism="missing_key",
                action="Check FK/PK key mapping and code drift between left and right relations.",
                evidence=f"{cnt} key(s) dropped after join{top_slice}.",
            )
        )
    if reason_counts.get("business_date_shifted_or_null", 0) > 0 or reason_counts.get("period_shifted_or_null", 0) > 0:
        cnt = reason_counts.get("business_date_shifted_or_null", 0) + reason_counts.get("period_shifted_or_null", 0)
        hints.append(
            QrHint(
                code="check_period_column_semantics",
                mechanism="period_shifted_or_null",
                action="Check timezone casts, COALESCE fallbacks, and date truncation on the period column.",
                evidence=f"{cnt} key(s) shifted or nullified in period column{top_slice}.",
            )
        )
    if reason_counts.get("amount_mismatch", 0) > 0:
        cnt = reason_counts["amount_mismatch"]
        hints.append(
            QrHint(
                code="check_amount_expression",
                mechanism="amount_mismatch",
                action="Audit arithmetic scaling, currency/rounding casts, and sign conventions on the amount column.",
                evidence=f"{cnt} key(s) mismatch on amount{top_slice}.",
            )
        )
    return hints
