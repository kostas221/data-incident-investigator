"""Verify left-side row cardinality for the supported SQLGlot JOIN profile."""

from dataclasses import asdict

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from contract_attribution import select_sql
from contracts import ContractError, relation
from dii_v1_1_kit.formal_constraints import check_join_fanout_safety


class UnsupportedJoin(ValueError):
    pass


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def unknown(reason):
    return {"status": "unknown", "safe": False, "explanation": reason}


def render_model(raw, spec):
    bindings = {table.split(".")[1]: relation(table) for table in spec.model_inputs}
    return select_sql(raw, bindings)


def equality_pairs(node, aliases):
    node = node.unnest()
    if isinstance(node, exp.And):
        return equality_pairs(node.left, aliases) + equality_pairs(node.right, aliases)
    if isinstance(node, exp.EQ):
        a, b = node.left.unnest(), node.right.unnest()
        if all(
            isinstance(col, exp.Column)
            and not col.db
            and not col.catalog
            and isinstance(col.this, exp.Identifier)
            for col in (a, b)
        ):
            sides = (a.table.lower(), b.table.lower())
            if sides == aliases:
                return [(a.name, b.name)]
            if sides == aliases[::-1]:
                return [(b.name, a.name)]
    raise UnsupportedJoin(
        "The ON clause must be a conjunction of qualified equalities across the two inputs."
    )


def inspect_join(sql, spec):
    statements = sqlglot.parse(sql, read="duckdb")
    query = statements[0] if len(statements) == 1 else None
    if not isinstance(query, exp.Select) or any(
        value
        for arg, value in query.args.items()
        if arg not in {"expressions", "from_", "joins"}
    ):
        raise UnsupportedJoin(
            "Only a single unfiltered, ungrouped SELECT is supported."
        )
    joins = query.args.get("joins") or []
    source = query.args.get("from_")
    if not source or len(joins) != 1 or len(spec.model_inputs) != 2:
        raise UnsupportedJoin(
            "Exactly one JOIN between two declared relations is required."
        )
    join = joins[0]
    left, right = source.this, join.this
    expected = spec.expected_relation
    other = next(table for table in spec.model_inputs if table != expected)
    for node, table in ((left, expected), (right, other)):
        if (
            not isinstance(node, exp.Table)
            or not isinstance(node.this, exp.Identifier)
            or any(
                value
                for k, value in node.args.items()
                if k not in {"this", "db", "alias"}
            )
            or (node.alias and node.args["alias"].args.get("columns"))
            or f"{node.db}.{node.name}".lower() != table.lower()
        ):
            raise UnsupportedJoin(
                "The declared business-grain relation must be the left JOIN input."
            )
    aliases = (left.alias_or_name.lower(), right.alias_or_name.lower())
    if aliases[0] == aliases[1]:
        raise UnsupportedJoin("The two JOIN inputs must have distinct aliases.")
    if (
        join.side not in {"", "LEFT"}
        or join.kind not in {"", "INNER", "OUTER"}
        or (join.side, join.kind) in {("", "OUTER"), ("LEFT", "INNER")}
        or not join.args.get("on")
        or any(
            value
            for k, value in join.args.items()
            if k not in {"this", "side", "kind", "on"}
        )
    ):
        raise UnsupportedJoin(
            "Only INNER and LEFT JOIN with an explicit ON clause are supported."
        )
    # Reject projection forms that can change cardinality or conceal the business key.
    for expr in query.expressions:
        if any(
            not isinstance(
                node,
                (
                    exp.Alias,
                    exp.Column,
                    exp.Identifier,
                    exp.Coalesce,
                    exp.Literal,
                    exp.Null,
                ),
            )
            for node in expr.walk()
        ):
            raise UnsupportedJoin("The projection contains an unsupported expression.")
    for key in spec.business_key:
        outputs = [
            e.unalias()
            for e in query.expressions
            if e.output_name.lower() == key.lower()
        ]
        if (
            len(outputs) != 1
            or not isinstance(outputs[0], exp.Column)
            or (outputs[0].table.lower(), outputs[0].name.lower())
            != (aliases[0], key.lower())
        ):
            raise UnsupportedJoin(
                "The projection must preserve qualified left business-key columns."
            )
    return (
        expected,
        other,
        join.side == "LEFT",
        equality_pairs(join.args["on"], aliases),
    )


def check_model_join(db, sql, spec):
    """Measure excess and lost rows independently, including offsetting effects."""
    try:
        left, right, preserves_left, pairs = inspect_join(sql, spec)
        pairs = list(dict.fromkeys((a.lower(), b.lower()) for a, b in pairs))
        proof = check_join_fanout_safety(
            db, left_relation=left, right_relation=right, key_pairs=pairs
        )
        columns = list(dict.fromkeys([*spec.business_key, *(a for a, _ in pairs)]))
        # Rename projected columns to keep generated aliases separate from bundle identifiers.
        index = {name.lower(): i for i, name in enumerate(columns)}
        left_projection = ", ".join(
            f"{quote(name)} AS k{i}" for i, name in enumerate(columns)
        )
        condition = " AND ".join(f"l.k{index[a]} = r.{quote(b)}" for a, b in pairs)
        group_keys = ", ".join(f"k{index[key.lower()]}" for key in spec.business_key)
        loss = "0" if preserves_left else "CASE WHEN matches = 0 THEN copies ELSE 0 END"
        counts = db.execute(f"""
            WITH left_groups AS (
                SELECT {left_projection}, count(*) AS copies
                FROM {relation(left)} GROUP BY ALL
            ), matched AS (
                SELECT l.*, count(r.{quote(pairs[0][1])}) AS matches
                FROM left_groups l LEFT JOIN {relation(right)} r ON {condition}
                GROUP BY ALL
            ), by_key AS (
                SELECT {group_keys},
                    sum(copies) AS input_rows,
                    sum(copies * greatest(matches - 1, 0)) AS extra,
                    sum({loss}) AS lost,
                    sum(CASE WHEN matches = 0 THEN copies ELSE 0 END) AS unmatched
                FROM matched GROUP BY ALL
            )
            SELECT coalesce(sum(input_rows), 0), coalesce(sum(extra), 0),
                   coalesce(sum(lost), 0), coalesce(sum(unmatched), 0),
                   count(*) FILTER (WHERE extra > 0),
                   count(*) FILTER (WHERE lost > 0)
            FROM by_key
        """).fetchone()
    except UnsupportedJoin as exc:
        return unknown(str(exc))
    except (ContractError, SqlglotError, duckdb.Error):
        return unknown("The JOIN could not be verified against the snapshot schema.")
    total, extra, lost, unmatched, fanout_keys, loss_keys = counts
    status = (
        "refuted_fanout_and_row_loss"
        if extra and lost
        else "refuted_fanout_counterexample"
        if extra
        else "refuted_row_loss"
        if lost
        else "empirical_row_preservation"
        if proof.duplicate_key_groups or proof.right_null_key_rows
        else "empirical_unique_on_snapshot"
    )
    return asdict(proof) | {
        "status": status,
        "safe": not (extra or lost),
        "join_type": "left" if preserves_left else "inner",
        "input_rows": total,
        "output_rows": total + extra - lost,
        "unmatched_left_rows": unmatched,
        "extra_rows": extra,
        "lost_rows": lost,
        "fanout_keys": fanout_keys,
        "loss_keys": loss_keys,
        "explanation": "Measured left-side preservation on this snapshot using the full ON clause.",
    }


def model_join_proof(db, raw, spec):
    try:
        sql = render_model(raw, spec)
    except (ContractError, SqlglotError, UnicodeError):
        return unknown(
            "The model could not be parsed as a SELECT over the declared inputs."
        )
    return check_model_join(db, sql, spec)
