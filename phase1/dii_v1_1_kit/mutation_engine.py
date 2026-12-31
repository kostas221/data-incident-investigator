"""AST-driven SQL mutation testing & mutation-score evaluation in isolated DuckDB.

Grounded in:
  - "Detecting Database Migration Non-equivalence through LLM-Assisted Mutation-Score-Guided Testing"
    (arXiv, August 2026)
  - Formal and Game-Theoretic Testing for SQL Query Migration Validation (AWS, November 2026)
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp as sg_exp

from .ast_sql_guard import _split_top_level_and


@dataclass(frozen=True)
class SqlMutant:
    mutant_id: str
    operator: str
    description: str
    sql: str


@dataclass(frozen=True)
class MutantOutcome:
    mutant_id: str
    operator: str
    killed: bool
    reason: str


@dataclass(frozen=True)
class MutationReport:
    total: int
    killed: int
    survived: int
    mutation_score: float
    outcomes: list[MutantOutcome]


def generate_sql_mutants(
    sql: str,
    *,
    amount_column: str | None = None,
    period_column: str | None = None,
    dialect: str = "duckdb",
) -> list[SqlMutant]:
    """Generate deterministic AST-based SQL mutants targeting common analytics-engineering bugs."""
    tree = sqlglot.parse_one(sql, read=dialect)
    mutants: list[SqlMutant] = []
    seen_sql: set[str] = {tree.sql(dialect=dialect)}

    def add(operator: str, description: str, mutated_tree: sg_exp.Expression) -> None:
        rendered = mutated_tree.sql(dialect=dialect)
        if rendered in seen_sql:
            return
        seen_sql.add(rendered)
        mutants.append(
            SqlMutant(
                mutant_id=f"m{len(mutants) + 1:02d}_{operator}",
                operator=operator,
                description=description,
                sql=rendered,
            )
        )

    # 1. Drop individual equality terms from composite JOIN ON predicates.
    for j_idx, join_node in enumerate(tree.find_all(sg_exp.Join)):
        on_expr = join_node.args.get("on")
        if on_expr is not None:
            terms = _split_top_level_and(on_expr)
            if len(terms) > 1:
                for drop_idx in range(len(terms)):
                    clone = tree.copy()
                    c_join = list(clone.find_all(sg_exp.Join))[j_idx]
                    c_terms = _split_top_level_and(c_join.args["on"])
                    remaining = [t.copy() for i, t in enumerate(c_terms) if i != drop_idx]
                    new_on = remaining[0] if len(remaining) == 1 else sg_exp.and_(*remaining)
                    c_join.set("on", new_on)
                    add(
                        "drop_composite_join_term",
                        f"Drop term #{drop_idx + 1} from composite JOIN ON",
                        clone,
                    )

    # 2. Flip JOIN side (LEFT <-> INNER).
    for j_idx, join_node in enumerate(tree.find_all(sg_exp.Join)):
        side = (join_node.side or "").upper()
        clone = tree.copy()
        c_join = list(clone.find_all(sg_exp.Join))[j_idx]
        if side == "LEFT":
            c_join.set("side", "")
            c_join.set("kind", "INNER")
            add("flip_join_left_to_inner", "Flip LEFT JOIN to INNER JOIN", clone)
        elif side in ("", "INNER"):
            c_join.set("side", "LEFT")
            c_join.set("kind", "")
            add("flip_join_inner_to_left", "Flip INNER JOIN to LEFT JOIN", clone)

    # 3. Drop DISTINCT modifier.
    for s_idx, sel in enumerate(tree.find_all(sg_exp.Select)):
        if sel.args.get("distinct") is not None:
            clone = tree.copy()
            list(clone.find_all(sg_exp.Select))[s_idx].set("distinct", None)
            add("drop_distinct", "Remove SELECT DISTINCT", clone)

    # 4. Flip WHERE comparison boundaries (> <-> >=, < <-> <=).
    boundary_swap = {
        sg_exp.GT: sg_exp.GTE,
        sg_exp.GTE: sg_exp.GT,
        sg_exp.LT: sg_exp.LTE,
        sg_exp.LTE: sg_exp.LT,
    }
    for where_clause in tree.find_all(sg_exp.Where):
        for cmp_type, replacement_type in boundary_swap.items():
            for occ_idx, _ in enumerate(where_clause.find_all(cmp_type)):
                clone = tree.copy()
                # Locate the same comparison node inside the cloned WHERE clause.
                targets = [n for w in clone.find_all(sg_exp.Where) for n in w.find_all(cmp_type)]
                if occ_idx < len(targets):
                    node = targets[occ_idx]
                    node.replace(replacement_type(this=node.this.copy(), expression=node.expression.copy()))
                    add("flip_comparison_boundary", f"Swap {cmp_type.__name__} -> {replacement_type.__name__}", clone)

    # 5. Drop COALESCE fallback (COALESCE(x, fallback) -> x).
    for c_idx, _ in enumerate(tree.find_all(sg_exp.Coalesce)):
        clone = tree.copy()
        target = list(clone.find_all(sg_exp.Coalesce))[c_idx]
        target.replace(target.this.copy())
        add("coalesce_drop_fallback", "Replace COALESCE(x, fallback) with x", clone)

    # 6. Inject NULL-rejecting WHERE filter on LEFT JOIN alias (Scenario C01).
    for s_idx, sel in enumerate(tree.find_all(sg_exp.Select)):
        for join_node in sel.args.get("joins", []):
            if (join_node.side or "").upper() == "LEFT" and isinstance(join_node.this, sg_exp.Table):
                alias = join_node.this.alias_or_name
                on_expr = join_node.args.get("on")
                right_col = None
                if on_expr is not None:
                    right_col = next(
                        (c.name for c in on_expr.find_all(sg_exp.Column) if c.table.lower() == alias.lower()),
                        None,
                    )
                if right_col:
                    clone = tree.copy()
                    c_sel = list(clone.find_all(sg_exp.Select))[s_idx]
                    pred = sg_exp.Not(
                        this=sg_exp.Is(
                            this=sg_exp.column(right_col, table=alias),
                            expression=sg_exp.Null(),
                        )
                    )
                    existing_where = c_sel.args.get("where")
                    if existing_where is None:
                        c_sel.set("where", sg_exp.Where(this=pred))
                    else:
                        c_sel.set("where", sg_exp.Where(this=sg_exp.and_(existing_where.this.copy(), pred)))
                    add("inject_null_rejecting_where", f"Collapse LEFT JOIN via WHERE {alias}.{right_col} IS NOT NULL", clone)

    # 7. Amount off-by-one (+1 cent) on projected amount column.
    if amount_column:
        clone = tree.copy()
        if isinstance(clone, sg_exp.Select):
            for proj in clone.expressions:
                if proj.alias_or_name.lower() == amount_column.lower():
                    if isinstance(proj, sg_exp.Alias):
                        proj.set("this", sg_exp.Add(this=proj.this.copy(), expression=sg_exp.Literal.number(1)))
                    else:
                        proj.replace(
                            sg_exp.alias_(
                                sg_exp.Add(this=proj.copy(), expression=sg_exp.Literal.number(1)),
                                amount_column,
                            )
                        )
                    add("amount_off_by_one", f"Perturb {amount_column} by +1 cent", clone)
                    break

    # 8. Period NULL drop on projected period column.
    if period_column:
        clone = tree.copy()
        if isinstance(clone, sg_exp.Select):
            for proj in clone.expressions:
                if proj.alias_or_name.lower() == period_column.lower():
                    if isinstance(proj, sg_exp.Alias):
                        proj.set("this", sg_exp.Null())
                    else:
                        proj.replace(sg_exp.alias_(sg_exp.Null(), period_column))
                    add("period_null_drop", f"Replace {period_column} with NULL", clone)
                    break

    return mutants


def evaluate_mutants_in_duckdb(
    *,
    golden_sql: str,
    mutants: Sequence[SqlMutant],
    setup_fn: Callable[[duckdb.DuckDBPyConnection], None],
    oracle_check: Callable[[list[tuple[Any, ...]], list[tuple[Any, ...]]], tuple[bool, str]] | None = None,
) -> MutationReport:
    """Execute golden SQL and every mutant in isolated in-memory DuckDB and compute mutation score."""
    with duckdb.connect(":memory:") as db:
        setup_fn(db)
        golden_rows = db.execute(golden_sql).fetchall()
        outcomes: list[MutantOutcome] = []
        for mutant in mutants:
            try:
                mutant_rows = db.execute(mutant.sql).fetchall()
            except duckdb.Error as exc:
                outcomes.append(MutantOutcome(mutant.mutant_id, mutant.operator, True, f"sql_error:{type(exc).__name__}"))
                continue
            if oracle_check is not None:
                killed, reason = oracle_check(golden_rows, mutant_rows)
            else:
                killed = Counter(golden_rows) != Counter(mutant_rows)
                reason = "row_multiset_differs" if killed else "equivalent_on_fixture"
            outcomes.append(MutantOutcome(mutant.mutant_id, mutant.operator, killed, reason))
    total = len(outcomes)
    killed_count = sum(1 for o in outcomes if o.killed)
    score = round(killed_count / total, 4) if total else 1.0
    return MutationReport(
        total=total,
        killed=killed_count,
        survived=total - killed_count,
        mutation_score=score,
        outcomes=outcomes,
    )
