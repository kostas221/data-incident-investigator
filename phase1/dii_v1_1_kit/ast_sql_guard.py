"""Exact AST comparison for one approved JOIN on compiled model SQL."""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp as sg_exp
from sqlglot.lineage import lineage as sqlglot_lineage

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
    if (
        isinstance(node, sg_exp.Is)
        and isinstance(node.expression, sg_exp.Null)
        and _is_direct_right_col(node.this, alias_lower)
    ):
        return True
    if isinstance(node, sg_exp.NullSafeEQ):
        a, b = _strip_parens(node.this), _strip_parens(node.expression)
        return (
            (isinstance(b, sg_exp.Null) and _is_direct_right_col(a, alias_lower))
            or (isinstance(a, sg_exp.Null) and _is_direct_right_col(b, alias_lower))
        )
    return False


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


def _literal_value(node: sg_exp.Expression) -> tuple[bool, Any]:
    node = _strip_parens(node)
    if isinstance(node, sg_exp.Literal):
        if node.is_string:
            return True, node.this
        try:
            return True, int(node.this)
        except ValueError:
            try:
                return True, float(node.this)
            except ValueError:
                return False, None
    if isinstance(node, sg_exp.Boolean):
        return True, bool(node.this)
    if isinstance(node, sg_exp.Null):
        return True, None
    return False, None


def _eval_coalesce_null_branch(expr: sg_exp.Expression, alias_lower: str) -> bool | None:
    """When a comparison compares COALESCE(r.col, lit) against literal(s) (in either order),
    test if the NULL fallback is rejected.

    Returns True if NULL is rejected, False if NULL is preserved, or None if not statically decidable.
    """
    expr = _strip_parens(expr)
    if not isinstance(expr, _STRICT_NULL_REJECTING_TYPES):
        return None
    left = _strip_parens(expr.this) if expr.this is not None else None
    rhs_node = _strip_parens(expr.expression) if expr.expression is not None else None
    flipped = False
    if isinstance(left, sg_exp.Coalesce) and any(
        _is_direct_right_col(arg, alias_lower) for arg in [left.this, *left.expressions]
    ):
        coalesce_node, other_node = left, rhs_node
    elif (
        isinstance(expr, (sg_exp.EQ, sg_exp.NEQ, sg_exp.GT, sg_exp.GTE, sg_exp.LT, sg_exp.LTE))
        and isinstance(rhs_node, sg_exp.Coalesce)
        and any(_is_direct_right_col(arg, alias_lower) for arg in [rhs_node.this, *rhs_node.expressions])
    ):
        coalesce_node, other_node = rhs_node, left
        flipped = True
    else:
        return None
    # Pick the first literal fallback after any right-table columns.
    fallback_node = next(
        (arg for arg in coalesce_node.expressions if not _is_direct_right_col(arg, alias_lower)),
        None,
    )
    if fallback_node is None:
        return None
    has_fb, fb = _literal_value(fallback_node)
    if not has_fb:
        return None
    if fb is None:
        return True
    if isinstance(expr, (sg_exp.EQ, sg_exp.NEQ, sg_exp.GT, sg_exp.GTE, sg_exp.LT, sg_exp.LTE)):
        if other_node is None:
            return None
        has_rhs, rhs = _literal_value(other_node)
        if not has_rhs or rhs is None:
            return True if rhs is None else None
        try:
            if isinstance(expr, sg_exp.EQ):
                return not (fb == rhs)
            if isinstance(expr, sg_exp.NEQ):
                return not (fb != rhs)
            if isinstance(expr, sg_exp.GT):
                return not (fb < rhs if flipped else fb > rhs)
            if isinstance(expr, sg_exp.GTE):
                return not (fb <= rhs if flipped else fb >= rhs)
            if isinstance(expr, sg_exp.LT):
                return not (fb > rhs if flipped else fb < rhs)
            if isinstance(expr, sg_exp.LTE):
                return not (fb >= rhs if flipped else fb <= rhs)
        except TypeError:
            return None
    if isinstance(expr, sg_exp.In) and expr.expressions:
        vals = []
        for item in expr.expressions:
            ok, val = _literal_value(item)
            if not ok:
                return None
            vals.append(val)
        return fb not in vals
    return None


def _is_null_safe_rejecting(expr: sg_exp.Expression, alias_lower: str) -> bool | None:
    """Handle IS DISTINCT FROM / IS NOT DISTINCT FROM under SQL 3-valued logic."""
    if isinstance(expr, sg_exp.NullSafeNEQ):
        a, b = _strip_parens(expr.this), _strip_parens(expr.expression)
        if isinstance(b, sg_exp.Null) and _is_direct_right_col(a, alias_lower):
            return True
        if isinstance(a, sg_exp.Null) and _is_direct_right_col(b, alias_lower):
            return True
        return False
    if isinstance(expr, sg_exp.NullSafeEQ):
        a, b = _strip_parens(expr.this), _strip_parens(expr.expression)
        if _is_direct_right_col(a, alias_lower):
            ok, val = _literal_value(b)
            if ok and val is not None:
                return True
            if ok and val is None:
                return False
        if _is_direct_right_col(b, alias_lower):
            ok, val = _literal_value(a)
            if ok and val is not None:
                return True
            if ok and val is None:
                return False
        return False
    return None


def _is_null_rejecting_conjunct(conjunct: sg_exp.Expression, alias_lower: str) -> bool:
    """Return True when a top-level WHERE conjunct rejects NULL-extended outer-join rows."""
    branches = _split_top_level_or(conjunct)
    # Any OR branch checking `r.col IS NULL` explicitly preserves unmatched outer rows.
    if any(_is_is_null_on_alias(branch, alias_lower) for branch in branches):
        return False

    def _single_rejects(expr: sg_exp.Expression) -> bool:
        expr = _strip_parens(expr)
        if _is_is_null_on_alias(expr, alias_lower):
            return False
        if isinstance(expr, sg_exp.Not) and _is_is_null_on_alias(expr.this, alias_lower):
            return True
        null_safe_result = _is_null_safe_rejecting(expr, alias_lower)
        if null_safe_result is not None:
            return null_safe_result
        coalesce_result = _eval_coalesce_null_branch(expr, alias_lower)
        if coalesce_result is not None:
            return coalesce_result
        if isinstance(expr, _STRICT_NULL_REJECTING_TYPES):
            return _references_alias_outside_coalesce(expr, alias_lower)
        return False

    return all(_single_rejects(branch) for branch in branches)


def detect_left_join_null_rejection(sql: str, dialect: str = "duckdb") -> list[LeftJoinCollapseFinding]:
    """Scenario C01: detect LEFT/RIGHT JOINs (including inside CTEs/subqueries) collapsed by a WHERE filter."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return []
    findings: list[LeftJoinCollapseFinding] = []
    for select_node in tree.find_all(sg_exp.Select):
        where_clause = select_node.args.get("where")
        if where_clause is None or where_clause.this is None:
            continue
        conjuncts = _split_top_level_and(where_clause.this)
        from_clause = select_node.args.get("from_")
        from_table = from_clause.this if from_clause is not None and isinstance(from_clause.this, sg_exp.Table) else None
        for join_node in select_node.args.get("joins", []):
            side = (join_node.side or "").upper()
            if side == "LEFT":
                tbl = join_node.this
                mechanism = "left_join_collapsed_by_where"
            elif side == "RIGHT":
                tbl = from_table
                mechanism = "right_join_collapsed_by_where"
            else:
                continue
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
                            mechanism=mechanism,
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

def _extract_canonical_eq_pairs(on_expr: sg_exp.Expression, left: str, right: str) -> set[tuple[str, str]] | None:
    """Return canonical {(left_col, right_col)} pairs for an AND-conjunction of simple equalities."""
    pairs: set[tuple[str, str]] = set()
    left_l, right_l = left.lower(), right.lower()
    for term in _split_top_level_and(on_expr):
        term = _strip_parens(term)
        if not isinstance(term, sg_exp.EQ):
            return None
        a, b = _strip_parens(term.this), _strip_parens(term.expression)
        if not (isinstance(a, sg_exp.Column) and isinstance(b, sg_exp.Column)):
            return None
        ta, tb = a.table.lower(), b.table.lower()
        if ta == left_l and tb == right_l:
            pair = (a.name, b.name)
        elif ta == right_l and tb == left_l:
            pair = (b.name, a.name)
        else:
            return None
        if pair in pairs:
            return None
        pairs.add(pair)
    return pairs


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
    new_joins = list(candidate.find_all(sg_exp.Join))
    if len(new_joins) != 1 or new_joins[0] not in candidate.args.get("joins", []):
        return False, "unsupported_join_shape"
    join, new_join = joins[0], new_joins[0]
    source = expected.args.get("from_")
    if (source is None or not isinstance(source.this, sg_exp.Table)
            or not isinstance(join.this, sg_exp.Table) or join.args.get("on") is None
            or new_join.args.get("on") is None):
        return False, "unsupported_relation"
    left, right = source.this.alias_or_name, join.this.alias_or_name
    if not left or not right or left.lower() == right.lower():
        return False, "invalid_aliases"
    if expected == candidate:
        return False, "no_change"
    collapse = detect_left_join_null_rejection(original_sql, dialect=dialect)
    if collapse:
        return False, f"{collapse[0].mechanism}_requires_manual_review"
    # Verify candidate JOIN ON matches the exact approved key set (order- and operand-swap-invariant).
    cand_pairs = _extract_canonical_eq_pairs(new_join.args["on"], left, right)
    required_pairs = {(k, k) for k in keys}
    if cand_pairs != required_pairs:
        return False, "unapproved_ast_modified"
    # Compare everything outside JOIN ON strictly (WHERE, SELECT, GROUP BY, aliases, join type, etc.).
    exp_copy = _normalize_identifier_quoting(expected)
    cand_copy = _normalize_identifier_quoting(candidate)
    exp_copy.args["joins"][0].set("on", None)
    cand_copy.args["joins"][0].set("on", None)
    if exp_copy != cand_copy:
        return False, "unapproved_ast_modified"
    return True, "ok_ast_verified"


def _extract_canonical_pairs_directed(
    on_expr: sg_exp.Expression, left: str, right: str
) -> set[tuple[str, str]] | None:
    """Return canonical {(left_col, right_col)} pairs for an AND-conjunction of equalities.

    Supports heterogeneous FK != PK pairs (e.g. o.customer_fk = c.id) and is invariant
    to conjunct ordering and operand swapping.
    """
    return _extract_canonical_eq_pairs(on_expr, left, right)


def _join_table_aliases_for_select(select_node: sg_exp.Select) -> list[tuple[sg_exp.Join, str, str]]:
    """Return (join_node, left_alias_or_name, right_alias_or_name) for each JOIN in a SELECT."""
    from_clause = select_node.args.get("from_")
    if from_clause is None or not isinstance(from_clause.this, sg_exp.Table):
        return []
    known_aliases = [from_clause.this.alias_or_name]
    out: list[tuple[sg_exp.Join, str, str]] = []
    for join_node in select_node.args.get("joins", []):
        if isinstance(join_node.this, sg_exp.Table):
            right_alias = join_node.this.alias_or_name
            out.append((join_node, known_aliases[0], right_alias))
            known_aliases.append(right_alias)
    return out


def _extract_allowed_multi_left_pairs(
    on_expr: sg_exp.Expression, left_aliases: set[str], right_alias: str
) -> set[tuple[str, str, str]] | None:
    """Return canonical {(left_alias_lower, left_col, right_col)} equality pairs."""
    pairs: set[tuple[str, str, str]] = set()
    right_l = right_alias.lower()
    for term in _split_top_level_and(on_expr):
        term = _strip_parens(term)
        if not isinstance(term, sg_exp.EQ):
            return None
        a, b = _strip_parens(term.this), _strip_parens(term.expression)
        if not (isinstance(a, sg_exp.Column) and isinstance(b, sg_exp.Column)):
            return None
        ta, tb = a.table.lower(), b.table.lower()
        if ta in left_aliases and tb == right_l:
            triple = (ta, a.name, b.name)
        elif tb in left_aliases and ta == right_l:
            triple = (tb, b.name, a.name)
        else:
            return None
        if triple in pairs:
            return None
        pairs.add(triple)
    return pairs


def extract_column_lineage_map(
    sql: str,
    *,
    schema: dict[str, dict[str, str]] | None = None,
    dialect: str = "duckdb",
) -> dict[str, list[str]]:
    """Compute output_column -> sorted unique leaf source 'table.column' references via SQLGlot lineage."""
    tree = sqlglot.parse_one(sql, read=dialect)
    if not isinstance(tree, sg_exp.Select):
        return {}
    result: dict[str, list[str]] = {}
    for proj in tree.expressions:
        col_name = proj.alias_or_name
        if not col_name or col_name == "*":
            continue
        try:
            node = sqlglot_lineage(col_name, sql, schema=schema, dialect=dialect)
        except Exception:
            result[col_name] = []
            continue
        sources: set[str] = set()
        for item in node.walk():
            if not item.downstream and isinstance(item.expression, sg_exp.Table):
                leaf_col = item.name.split(".")[-1]
                sources.add(f"{item.expression.name}.{leaf_col}")
        result[col_name] = sorted(sources)
    return result


def verify_join_patch_with_lineage(
    *,
    original_sql: str,
    patched_sql: str,
    key_pairs: Sequence[tuple[str, str]],
    target_alias: str | None = None,
    schema: dict[str, dict[str, str]] | None = None,
    dialect: str = "duckdb",
) -> tuple[bool, str]:
    """Verify a JOIN ON-only patch across CTEs, multi-join queries, and FK != PK key pairs.

    Confirms:
      1. Exactly one JOIN ON predicate changed across the entire AST (including CTEs).
      2. The changed join matches `target_alias` (when supplied) and uses exactly `key_pairs`.
      3. No LEFT/RIGHT JOIN is collapsed by a NULL-rejecting WHERE predicate.
      4. Every output column keeps identical leaf table.column lineage before and after the patch.
    """
    pairs = list(key_pairs)
    if not pairs or len(set(pairs)) != len(pairs):
        return False, "invalid_contract"
    if any(not lcol or not rcol for lcol, rcol in pairs):
        return False, "invalid_contract"
    try:
        old_list, new_list = [sqlglot.parse(s, read=dialect) for s in (original_sql, patched_sql)]
    except sqlglot.errors.SqlglotError:
        return False, "invalid_sql"
    if any(len(x) != 1 or not isinstance(x[0], sg_exp.Select) for x in (old_list, new_list)):
        return False, "expected_one_select"
    expected, candidate = old_list[0], new_list[0]
    if expected == candidate:
        return False, "no_change"
    collapse = detect_left_join_null_rejection(original_sql, dialect=dialect)
    if collapse:
        return False, f"{collapse[0].mechanism}_requires_manual_review"

    exp_norm = _normalize_identifier_quoting(expected)
    cand_norm = _normalize_identifier_quoting(candidate)
    exp_selects = list(exp_norm.find_all(sg_exp.Select))
    cand_selects = list(cand_norm.find_all(sg_exp.Select))
    if len(exp_selects) != len(cand_selects):
        return False, "unapproved_ast_modified"

    changed: list[tuple[sg_exp.Select, int, sg_exp.Join, sg_exp.Join, set[str]]] = []
    for e_sel, c_sel in zip(exp_selects, cand_selects):
        e_joins = e_sel.args.get("joins", [])
        c_joins = c_sel.args.get("joins", [])
        if len(e_joins) != len(c_joins):
            return False, "unapproved_ast_modified"
        from_clause = e_sel.args.get("from_")
        available_left: set[str] = set()
        if from_clause is not None and isinstance(from_clause.this, sg_exp.Table):
            available_left.add(from_clause.this.alias_or_name.lower())
        for idx, (e_j, c_j) in enumerate(zip(e_joins, c_joins)):
            if e_j != c_j:
                if e_j.args.get("on") is None or c_j.args.get("on") is None:
                    return False, "unsupported_join_shape"
                changed.append((e_sel, idx, e_j, c_j, set(available_left)))
            if isinstance(e_j.this, sg_exp.Table):
                available_left.add(e_j.this.alias_or_name.lower())

    if len(changed) != 1:
        return False, "unapproved_ast_modified"

    _, join_idx, e_join, c_join, left_aliases = changed[0]
    if not isinstance(e_join.this, sg_exp.Table) or not isinstance(c_join.this, sg_exp.Table):
        return False, "unsupported_relation"
    right_alias = e_join.this.alias_or_name
    if target_alias is not None and right_alias.lower() != target_alias.lower():
        return False, "wrong_target_join"
    if not left_aliases or right_alias.lower() in left_aliases:
        return False, "invalid_aliases"

    # Strip the single target ON predicate from both normalized ASTs and verify strict equality.
    e_sel_idx = exp_selects.index(changed[0][0])
    e_target_join = exp_selects[e_sel_idx].args["joins"][join_idx]
    c_target_join = cand_selects[e_sel_idx].args["joins"][join_idx]
    new_on = c_target_join.args["on"].copy()
    e_target_join.set("on", None)
    c_target_join.set("on", None)
    if exp_norm != cand_norm:
        return False, "unapproved_ast_modified"

    cand_triples = _extract_allowed_multi_left_pairs(new_on, left_aliases, right_alias)
    if cand_triples is None:
        return False, "unapproved_ast_modified"
    cand_col_pairs = {(lcol, rcol) for _, lcol, rcol in cand_triples}
    if cand_col_pairs != set(pairs) or len(cand_triples) != len(pairs):
        return False, "unapproved_ast_modified"

    # Verify column-level lineage did not silently re-route any projected output column.
    if extract_column_lineage_map(original_sql, schema=schema, dialect=dialect) != extract_column_lineage_map(
        patched_sql, schema=schema, dialect=dialect
    ):
        return False, "lineage_changed"

    return True, "ok_ast_and_lineage_verified"


_CLAUSE_STOP_TOKENS = frozenset({
    "WHERE",
    "GROUP",
    "HAVING",
    "ORDER",
    "LIMIT",
    "QUALIFY",
    "UNION",
    "INTERSECT",
    "EXCEPT",
    "JOIN",
    "LEFT",
    "RIGHT",
    "INNER",
    "FULL",
    "CROSS",
    "NATURAL",
    "OUTER",
    "SEMI",
    "ANTI",
    "WINDOW",
    "FETCH",
    "OFFSET",
    "SETTINGS",
    "FORMAT",
    "SEMICOLON",
    "R_PAREN",
})


_JINJA_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)


def _find_join_on_spans(sql: str, dialect: str = "duckdb") -> list[tuple[str, int, int]]:
    """Return [(right_alias, on_expr_start, on_expr_end)] using SQLGlot lexer offsets.

    Correctly ignores keywords, `--`, and `/*` inside SQL string literals and handles
    multi-join queries, CTEs, and nested parenthesized subqueries/predicates.
    """
    tokens = sqlglot.tokenize(sql, read=dialect)
    spans: list[tuple[str, int, int]] = []
    paren_depth = 0
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        ttype = tok.token_type.name
        if ttype == "L_PAREN":
            paren_depth += 1
        elif ttype == "R_PAREN":
            paren_depth = max(0, paren_depth - 1)
        elif ttype == "JOIN":
            join_depth = paren_depth
            j = i + 1
            last_ident = ""
            # Scan join target until top-level ON (or clause terminator).
            while j < n:
                t = tokens[j]
                tname = t.token_type.name
                if tname == "L_PAREN":
                    paren_depth += 1
                elif tname == "R_PAREN":
                    if paren_depth == join_depth:
                        break
                    paren_depth -= 1
                elif paren_depth == join_depth:
                    if tname == "ON":
                        expr_start_idx = j + 1
                        if expr_start_idx >= n:
                            break
                        k = expr_start_idx
                        while k < n:
                            tk = tokens[k]
                            tkname = tk.token_type.name
                            if tkname == "L_PAREN":
                                paren_depth += 1
                            elif tkname == "R_PAREN":
                                if paren_depth == join_depth:
                                    break
                                paren_depth -= 1
                            elif paren_depth == join_depth and tkname in _CLAUSE_STOP_TOKENS:
                                break
                            k += 1
                        if k > expr_start_idx:
                            spans.append((
                                last_ident,
                                tokens[expr_start_idx].start,
                                tokens[k - 1].end + 1,
                            ))
                        i = k - 1
                        break
                    if tname in ("VAR", "IDENTIFIER") and t.text.upper() != "AS":
                        last_ident = t.text.strip('"')
                    elif tname in _CLAUSE_STOP_TOKENS:
                        i = j - 1
                        break
                j += 1
        i += 1
    return spans


def patch_join_on_ast(
    source_sql: str,
    *,
    key_pairs: Sequence[tuple[str, str]],
    left_alias: str,
    target_alias: str | None = None,
    dialect: str = "duckdb",
) -> str:
    """Replace exactly one JOIN ON predicate in raw SQL/dbt source without corrupting comments or literals.

    Masks Jinja `{{ ... }}` / `{% ... %}` / `{# ... #}` blocks with length-preserving placeholders
    during tokenization so byte offsets in the original dbt SQL source remain exact.
    """
    if not key_pairs:
        raise ValueError("key_pairs must not be empty")
    masked_chars = list(source_sql)
    for match in _JINJA_RE.finditer(source_sql):
        span_len = match.end() - match.start()
        placeholder = "__dii_j_" + ("0" * max(0, span_len - 8))
        masked_chars[match.start() : match.end()] = list(placeholder[:span_len])
    masked = "".join(masked_chars)

    spans = _find_join_on_spans(masked, dialect=dialect)
    if target_alias is not None:
        matches = [s for s in spans if s[0].lower() == target_alias.lower()]
    else:
        matches = spans
    if len(matches) != 1:
        raise ValueError(f"Expected exactly 1 target JOIN ON clause, found {len(matches)}")
    right_alias, start, end = matches[0]
    predicate = sg_exp.and_(
        *(
            sg_exp.EQ(
                this=sg_exp.column(lcol, table=left_alias),
                expression=sg_exp.column(rcol, table=right_alias),
            )
            for lcol, rcol in key_pairs
        )
    )
    return source_sql[:start] + predicate.sql(dialect=dialect) + source_sql[end:]
