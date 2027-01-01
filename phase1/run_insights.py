"""Create snapshot-bound dashboard evidence while the verified sandbox is open."""

from collections import Counter
from dataclasses import asdict

import duckdb
import sqlglot
from sqlglot import exp

from contract_attribution import select_sql
from contracts import relation
from dii_v1_1_kit import (
    build_openlineage_column_facet,
    build_qr_hints,
    check_join_fanout_safety,
    project_spec_to_odcs,
    summarize_failing_slice,
)


def insights(snapshot, spec, evidence):
    left, right = spec.model_inputs
    bindings = {t.split(".")[1]: relation(t) for t in spec.model_inputs}
    sql = select_sql(evidence["sql"]["after"].encode(), bindings)
    join = sqlglot.parse_one(sql, read="duckdb").args["joins"][0]
    pairs = [(eq.left.name, eq.right.name) for eq in join.args["on"].find_all(exp.EQ)]
    with duckdb.connect(
        str(snapshot), read_only=True, config={"enable_external_access": False}
    ) as db:
        cursor = db.execute(f"SELECT * FROM {relation(left)} ORDER BY ALL")
        columns = [d[0] for d in cursor.description]
        rows = [dict(zip(columns, r, strict=True)) for r in cursor.fetchall()]
        diff = evidence["row_diff"]
        summary = summarize_failing_slice(
            rows,
            business_key=spec.business_key,
            failing_keys=[tuple(r["key"]) for r in diff],
            excluded_columns=[spec.amount_column],
        )
        hints = build_qr_hints(
            reason_counts=Counter(r["reason"] for r in diff),
            causal_predicates=summary.predicates,
        )
        proof = check_join_fanout_safety(
            db, left_relation=left, right_relation=right, key_pairs=pairs
        )
    lineage = build_openlineage_column_facet(
        sql,
        namespace="duckdb://dii/" + spec.project_id,
        output_dataset=spec.observed_relation,
    )
    return {
        "summary": asdict(summary) | {"hints": [asdict(h) for h in hints]},
        "join": asdict(proof),
        "exports": {
            "odcs": project_spec_to_odcs(spec),
            "openlineage": lineage["dataset"] | {"facets": lineage["facets"]},
        },
    }
