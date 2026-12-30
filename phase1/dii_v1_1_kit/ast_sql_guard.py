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
    predicates = [sg_exp.EQ(this=sg_exp.column(k, table=left),
                             expression=sg_exp.column(k, table=right)) for k in keys]
    join.set("on", sg_exp.and_(*predicates))
    if _normalize_identifier_quoting(expected) != _normalize_identifier_quoting(candidate):
        return False, "unapproved_ast_modified"
    return True, "ok_ast_verified"
