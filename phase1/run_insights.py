"""Create snapshot-bound dashboard evidence while the verified sandbox is open."""

from collections import Counter
from dataclasses import asdict

import duckdb
from sqlglot.errors import SqlglotError

from contracts import ContractError, relation
from dii_v1_1_kit import (
    build_openlineage_column_facet,
    build_qr_hints,
    project_spec_to_odcs,
    summarize_failing_slice,
)
from join_checks import check_model_join, quote, render_model, unknown

SUMMARY_LIMIT = 4096


def insights(snapshot, spec, evidence):
    try:
        sql = render_model(evidence["sql"]["after"].encode(), spec)
    except (ContractError, SqlglotError, UnicodeError):
        sql = None
    with duckdb.connect(
        str(snapshot), read_only=True, config={"enable_external_access": False}
    ) as db:
        source = relation(spec.expected_relation)
        total_rows = db.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
        schema = db.execute(f"DESCRIBE {source}").fetchall()
        attributes = [
            name
            for name, kind, *_ in schema
            if name not in {*spec.business_key, spec.amount_column}
            and kind in {"VARCHAR", "DATE", "BOOLEAN"}
        ][:8]
        projection = ", ".join(quote(c) for c in (*spec.business_key, *attributes))
        cursor = db.execute(
            f"SELECT {projection} FROM {source} ORDER BY ALL LIMIT {SUMMARY_LIMIT}"
        )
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
        proof = (
            check_model_join(db, sql, spec)
            if sql
            else unknown("The deployed SQL could not be parsed.")
        )
    exports = {"odcs": project_spec_to_odcs(spec)}
    if sql:
        try:
            lineage = build_openlineage_column_facet(
                sql,
                namespace="duckdb://dii/" + spec.project_id,
                output_dataset=spec.observed_relation,
            )
        except (ContractError, SqlglotError, ValueError):
            pass
        else:
            exports["openlineage"] = lineage["dataset"] | {"facets": lineage["facets"]}
    return {
        "summary": asdict(summary)
        | {"hints": [asdict(h) for h in hints], "population_rows": total_rows},
        "join": proof,
        "exports": exports,
    }
