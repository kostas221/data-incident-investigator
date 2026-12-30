"""Exact AST comparison for one approved JOIN on compiled model SQL."""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp as sg_exp

_LOWER_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _normalize_identifier_quoting(node: sg_exp.Expression) -> sg_exp.Expression:
    """Clear redundant quotes on lowercase ASCII identifiers without affecting case-sensitive names."""
    clone = node.copy()
    for ident in clone.find_all(sg_exp.Identifier):
        if ident.args.get("quoted") and isinstance(ident.this, str) and _LOWER_IDENT.fullmatch(ident.this):
            ident.set("quoted", False)
    return clone

@dataclass(frozen=True)
class JoinDescriptor:
    right_table: str
    alias: str
    join_kind: str
    on_predicate_sql: str


@dataclass(frozen=True)
class LeftJoinCollapseFinding:
    right_table: str
    alias: str
    predicate_sql: str
    mechanism: str = "left_join_collapsed_by_where"


def _strip_parens(node: sg_exp.Expression) -> sg_exp.Expression:
    while isinstance(node, sg_exp.Paren):
        node = node.this
    return node


def _split_top_level_and(node: sg_exp.Expression) -> list[sg_exp.Expression]:
    node = _strip_parens(node)
    if isinstance(node, sg_exp.And):
        return _split_top_level_and(node.this) + _split_top_level_and(node.expression)
    return [node]


def _split_top_level_or(node: sg_exp.Expression) -> list[sg_exp.Expression]:
    node = _strip_parens(node)
    if isinstance(node, sg_exp.Or):
        return _split_top_level_or(node.this) + _split_top_level_or(node.expression)
    return [node]


def _is_direct_right_col(node: sg_exp.Expression, alias_lower: str) -> bool:
    node = _strip_parens(node)
    return isinstance(node, sg_exp.Column) and node.table.lower() == alias_lower


def _is_is_null_on_alias(node: sg_exp.Expression, alias_lower: str) -> bool:
    node = _strip_parens(node)
    return (
        isinstance(node, sg_exp.Is)
        and isinstance(node.expression, sg_exp.Null)
        and _is_direct_right_col(node.this, alias_lower)
    )


def _references_alias_outside_coalesce(node: sg_exp.Expression, alias_lower: str) -> bool:
    if isinstance(node, sg_exp.Coalesce):
        return False
    if isinstance(node, sg_exp.Column) and node.table.lower() == alias_lower:
        return True
    return any(_references_alias_outside_coalesce(child, alias_lower) for child in node.iter_expressions())


_STRICT_NULL_REJECTING_TYPES = (
    sg_exp.EQ,
    sg_exp.NEQ,
    sg_exp.GT,
    sg_exp.GTE,
    sg_exp.LT,
    sg_exp.LTE,
    sg_exp.In,
    sg_exp.Like,
    sg_exp.ILike,
    sg_exp.Between,
    sg_exp.SimilarTo,
    sg_exp.RegexpLike,
)


def _is_null_rejecting_conjunct(conjunct: sg_exp.Expression, alias_lower: str) -> bool:
    """Return True when a top-level WHERE conjunct rejects NULL-extended right-table rows."""
    branches = _split_top_level_or(conjunct)
    # Any OR branch checking `r.col IS NULL` explicitly preserves unmatched left rows.
    if any(_is_is_null_on_alias(branch, alias_lower) for branch in branches):
        return False

    def _single_rejects(expr: sg_exp.Expression) -> bool:
        expr = _strip_parens(expr)
        if _is_is_null_on_alias(expr, alias_lower):
            return False
        if isinstance(expr, sg_exp.Not) and _is_is_null_on_alias(expr.this, alias_lower):
            return True
        if isinstance(expr, _STRICT_NULL_REJECTING_TYPES):
            return _references_alias_outside_coalesce(expr, alias_lower)
        return False

    return all(_single_rejects(branch) for branch in branches)


def detect_left_join_null_rejection(sql: str, dialect: str = "duckdb") -> list[LeftJoinCollapseFinding]:
    """Scenario C01: detect LEFT JOINs silently collapsed into INNER JOINs by a WHERE filter."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return []
    if not isinstance(tree, sg_exp.Select):
        return []
    where_clause = tree.args.get("where")
    if where_clause is None or where_clause.this is None:
        return []
    conjuncts = _split_top_level_and(where_clause.this)
    findings: list[LeftJoinCollapseFinding] = []
    for join_node in tree.args.get("joins", []):
        side = (join_node.side or "").upper()
        if side != "LEFT":
            continue
        tbl = join_node.this
        if not isinstance(tbl, sg_exp.Table):
            continue
        alias = tbl.alias_or_name
        alias_lower = alias.lower()
        for conjunct in conjuncts:
            if _is_null_rejecting_conjunct(conjunct, alias_lower):
                findings.append(
                    LeftJoinCollapseFinding(
                        right_table=tbl.name,
                        alias=alias,
                        predicate_sql=conjunct.sql(dialect=dialect),
                    )
                )
    return findings


def extract_joins(sql: str, dialect: str = "duckdb") -> list[JoinDescriptor]:
    tree = sqlglot.parse_one(sql, read=dialect)
    out: list[JoinDescriptor] = []
    for join_node in tree.find_all(sg_exp.Join):
        tbl = join_node.this
        right_name = tbl.name if hasattr(tbl, "name") else tbl.sql(dialect=dialect)
        alias = tbl.alias_or_name if hasattr(tbl, "alias_or_name") else right_name
        kind_parts = [p for p in (join_node.side, join_node.kind) if p]
        join_kind = " ".join(kind_parts).upper() or "INNER"
        on_expr = join_node.args.get("on")
        on_sql = on_expr.sql(dialect=dialect) if on_expr is not None else ""
        out.append(
            JoinDescriptor(
                right_table=right_name,
                alias=alias,
                join_kind=join_kind,
                on_predicate_sql=on_sql,
            )
        )
    return out

def verify_patch_is_join_only(*, original_sql: str, patched_sql: str,
                              allowed_join_columns: Sequence[str],
                              dialect: str = "duckdb") -> tuple[bool, str]:
    """Columns are the exact required same-name key set from the project contract."""
    keys = list(allowed_join_columns)
    if not keys or len(set(keys)) != len(keys):
        return False, "invalid_contract"
    try:
        old, new = [sqlglot.parse(sql, read=dialect) for sql in (original_sql, patched_sql)]
    except sqlglot.errors.SqlglotError:
        return False, "invalid_sql"
    if any(len(x) != 1 or not isinstance(x[0], sg_exp.Select) for x in (old, new)):
        return False, "expected_one_select"
    expected, candidate = old[0], new[0]
    joins = list(expected.find_all(sg_exp.Join))
    if len(joins) != 1 or joins[0] not in expected.args.get("joins", []):
        return False, "unsupported_join_shape"
    join = joins[0]
    source = expected.args.get("from_")
    if (source is None or not isinstance(source.this, sg_exp.Table)
            or not isinstance(join.this, sg_exp.Table) or join.args.get("on") is None):
        return False, "unsupported_relation"
    left, right = source.this.alias_or_name, join.this.alias_or_name
    if not left or not right or left.lower() == right.lower():
        return False, "invalid_aliases"
    if expected == candidate:
        return False, "no_change"
    if detect_left_join_null_rejection(original_sql, dialect=dialect):
        return False, "left_join_collapsed_by_where_requires_manual_review"
    predicates = [sg_exp.EQ(this=sg_exp.column(k, table=left),
                             expression=sg_exp.column(k, table=right)) for k in keys]
    join.set("on", sg_exp.and_(*predicates))
    if _normalize_identifier_quoting(expected) != _normalize_identifier_quoting(candidate):
        return False, "unapproved_ast_modified"
    return True, "ok_ast_verified"
