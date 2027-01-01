"""ODCS v3.1 Data Contract & OpenLineage ColumnLineageDatasetFacet adapters.

Zero external dependencies (uses Python stdlib + `sqlglot` lineage helper).
Aligned with:
  - Open Data Contract Standard (ODCS) v3.1.0 (Linux Foundation Bitol)
  - OpenLineage ColumnLineageDatasetFacet 1-2-0
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .ast_sql_guard import extract_column_lineage_map

ODCS_API_VERSION = "v3.1.0"
OPENLINEAGE_COLUMN_LINEAGE_SCHEMA = (
    "https://openlineage.io/spec/facets/1-2-0/ColumnLineageDatasetFacet.json"
)


def _spec_field(spec: Any, name: str, default: Any = None) -> Any:
    if isinstance(spec, Mapping):
        return spec.get(name, default)
    return getattr(spec, name, default)


def _policy_to_dict(policy: Any) -> dict[str, Any] | None:
    if policy is None:
        return None
    if isinstance(policy, Mapping):
        return {
            "allowed_join_columns": list(policy["allowed_join_columns"]),
            "row_diff_reason": policy["row_diff_reason"],
            "singular_failure_reason": policy["singular_failure_reason"],
        }
    return {
        "allowed_join_columns": list(policy.allowed_join_columns),
        "row_diff_reason": policy.row_diff_reason,
        "singular_failure_reason": policy.singular_failure_reason,
    }


def project_spec_to_odcs(spec: Any) -> dict[str, Any]:
    """Convert a `ProjectSpec` (object or dict) into an ODCS v3.1.0 DataContract dict."""
    project_id = _spec_field(spec, "project_id")
    dbt_project = _spec_field(spec, "dbt_project")
    metric = _spec_field(spec, "metric")
    business_key = list(_spec_field(spec, "business_key"))
    period_col = _spec_field(spec, "period_column")
    amount_col = _spec_field(spec, "amount_column")
    expected_rel = _spec_field(spec, "expected_relation")
    observed_rel = _spec_field(spec, "observed_relation")
    policy = _policy_to_dict(_spec_field(spec, "remediation_policy"))

    def properties_for(rel_role: str) -> list[dict[str, Any]]:
        props = [
            {
                "name": col,
                "logicalType": "string",
                "primaryKey": True,
                "primaryKeyPosition": idx + 1,
                "required": True,
            }
            for idx, col in enumerate(business_key)
        ]
        props.append({
            "name": period_col,
            "logicalType": "date",
            "required": True,
            "customProperties": [{"property": "dii.role", "value": "period"}],
        })
        props.append({
            "name": amount_col,
            "logicalType": "integer",
            "required": True,
            "customProperties": [{"property": "dii.role", "value": "amount"}],
        })
        return props

    custom_props: list[dict[str, Any]] = [
        {"property": "dii.schema_version", "value": _spec_field(spec, "schema_version", 1)},
        {"property": "dii.dbt_project", "value": dbt_project},
        {"property": "dii.metric", "value": metric},
        {"property": "dii.currency", "value": _spec_field(spec, "currency")},
        {"property": "dii.timezone", "value": _spec_field(spec, "timezone")},
        {"property": "dii.metric_relation", "value": _spec_field(spec, "metric_relation")},
        {"property": "dii.metric_amount_column", "value": _spec_field(spec, "metric_amount_column")},
        {"property": "dii.contract", "value": _spec_field(spec, "contract")},
        {"property": "dii.eligible_rows", "value": _spec_field(spec, "eligible_rows")},
        {"property": "dii.model_inputs", "value": list(_spec_field(spec, "model_inputs", ()))},
        {"property": "dii.loaded_relation", "value": _spec_field(spec, "loaded_relation")},
        {"property": "dii.loaded_at_column", "value": _spec_field(spec, "loaded_at_column")},
        {"property": "dii.source_relation", "value": _spec_field(spec, "source_relation")},
        {"property": "dii.source_recorded_at_column", "value": _spec_field(spec, "source_recorded_at_column")},
        {"property": "dii.source_count_column", "value": _spec_field(spec, "source_count_column")},
    ]
    additional = _spec_field(spec, "additional_load_checks")
    if additional:
        custom_props.append({
            "property": "dii.additional_load_checks",
            "value": [list(pair) for pair in additional],
        })
    if policy is not None:
        custom_props.append({"property": "dii.remediation_policy", "value": policy})

    return {
        "apiVersion": ODCS_API_VERSION,
        "kind": "DataContract",
        "id": f"dii:{project_id}:{metric}",
        "name": f"{project_id} — {metric}",
        "version": str(_spec_field(spec, "schema_version", 1)),
        "status": "active",
        "schema": [
            {
                "name": expected_rel,
                "physicalName": expected_rel,
                "logicalType": "object",
                "customProperties": [{"property": "dii.role", "value": "expected"}],
                "properties": properties_for("expected"),
            },
            {
                "name": observed_rel,
                "physicalName": observed_rel,
                "logicalType": "object",
                "customProperties": [{"property": "dii.role", "value": "observed"}],
                "properties": properties_for("observed"),
                "quality": [
                    {
                        "type": "custom",
                        "engine": "dbt",
                        "implementation": {"test": {"shop":"assert_store_join_preserves_orders","invoices":"assert_invoice_composite_join_preserves_grain"}.get(project_id, _spec_field(spec,"contract"))},
                        "name": _spec_field(spec, "contract"),
                        "description": (
                            f"Preserve 1 row, {period_col}, and {amount_col} "
                            f"per ({', '.join(business_key)}) against {expected_rel}."
                        ),
                    }
                ],
            },
        ],
        "customProperties": custom_props,
    }


def odcs_to_project_spec_dict(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Convert an ODCS v3.x DataContract dict back into a lossless `ProjectSpec` dict."""
    if doc.get("kind") != "DataContract" or not str(doc.get("apiVersion", "")).startswith("v3"):
        raise ValueError("Expected ODCS v3 DataContract")
    objects = doc.get("schema", [])
    if len(objects) < 2:
        raise ValueError("ODCS contract must define expected and observed schema objects")

    def role_of(obj: Mapping[str, Any]) -> str | None:
        return next(
            (p["value"] for p in obj.get("customProperties", []) if p.get("property") == "dii.role"),
            None,
        )

    expected_obj = next((o for o in objects if role_of(o) == "expected"), None)
    observed_obj = next((o for o in objects if role_of(o) == "observed"), None)
    if expected_obj is None or observed_obj is None:
        raise ValueError("ODCS contract missing dii.role expected/observed objects")

    props_map = {p["property"]: p["value"] for p in doc.get("customProperties", [])}
    pk_props = sorted(
        (p for p in expected_obj.get("properties", []) if p.get("primaryKey")),
        key=lambda p: int(p.get("primaryKeyPosition", 0)),
    )
    period_col = next(
        (
            p["name"]
            for p in expected_obj.get("properties", [])
            if any(cp.get("property") == "dii.role" and cp.get("value") == "period" for cp in p.get("customProperties", []))
        ),
        None,
    )
    amount_col = next(
        (
            p["name"]
            for p in expected_obj.get("properties", [])
            if any(cp.get("property") == "dii.role" and cp.get("value") == "amount" for cp in p.get("customProperties", []))
        ),
        None,
    )
    if not pk_props or not period_col or not amount_col:
        raise ValueError("ODCS contract missing primaryKey, period, or amount properties")

    contract_id = str(doc.get("id", ""))
    parts = contract_id.split(":")
    project_id = parts[1] if len(parts) >= 3 else contract_id

    result: dict[str, Any] = {
        "schema_version": props_map.get("dii.schema_version", 1),
        "project_id": project_id,
        "dbt_project": props_map["dii.dbt_project"],
        "metric": props_map["dii.metric"],
        "currency": props_map["dii.currency"],
        "timezone": props_map["dii.timezone"],
        "period_column": period_col,
        "amount_column": amount_col,
        "business_key": [p["name"] for p in pk_props],
        "expected_relation": expected_obj["physicalName"],
        "observed_relation": observed_obj["physicalName"],
        "metric_relation": props_map["dii.metric_relation"],
        "metric_amount_column": props_map["dii.metric_amount_column"],
        "contract": props_map["dii.contract"],
        "eligible_rows": props_map["dii.eligible_rows"],
        "model_inputs": props_map["dii.model_inputs"],
        "loaded_relation": props_map["dii.loaded_relation"],
        "loaded_at_column": props_map["dii.loaded_at_column"],
        "source_relation": props_map["dii.source_relation"],
        "source_recorded_at_column": props_map["dii.source_recorded_at_column"],
        "source_count_column": props_map["dii.source_count_column"],
    }
    if "dii.additional_load_checks" in props_map:
        result["additional_load_checks"] = props_map["dii.additional_load_checks"]
    if "dii.remediation_policy" in props_map:
        result["remediation_policy"] = props_map["dii.remediation_policy"]
    return result


def extract_odcs_extensions(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Extract ODCS v3.1/v3.2 measures, dimensions, and inert sanitized AI context metadata.

    AI context is explicitly treated as untrusted external data: instruction-override phrases
    cannot alter policy, permissions, or verification rules.
    """
    measures: list[str] = []
    dimensions: list[str] = []
    ai_notes: list[str] = []
    for obj in doc.get("schema", []):
        for prop in obj.get("properties", []):
            name = str(prop.get("name", ""))
            role = next(
                (
                    cp.get("value")
                    for cp in prop.get("customProperties", [])
                    if cp.get("property") == "dii.role"
                ),
                None,
            )
            if role == "amount" or prop.get("logicalType") in {"integer", "number"} and prop.get("classification") == "measure":
                measures.append(name)
            elif role == "period" or prop.get("partitioned") or prop.get("classification") == "dimension":
                dimensions.append(name)
    raw_ai = doc.get("aiContext") or doc.get("ai_context")
    if isinstance(raw_ai, str) and raw_ai.strip():
        ai_notes.append(raw_ai.strip()[:500])
    elif isinstance(raw_ai, Mapping):
        for k, v in raw_ai.items():
            if isinstance(v, str) and v.strip():
                ai_notes.append(f"{k}: {v.strip()[:250]}")
    return {
        "api_version": str(doc.get("apiVersion", "")),
        "measures": sorted(set(measures)),
        "dimensions": sorted(set(dimensions)),
        "ai_context_inert": ai_notes,
    }


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def odcs_to_yaml(value: Any, *, indent: int = 0) -> str:
    """Zero-dependency deterministic YAML emitter for ODCS v3 contracts."""
    pad = " " * indent
    if isinstance(value, Mapping):
        lines: list[str] = []
        for k, v in value.items():
            if isinstance(v, (Mapping, list)) and v:
                lines.append(f"{pad}{k}:")
                lines.append(odcs_to_yaml(v, indent=indent + 2))
            elif isinstance(v, list):
                lines.append(f"{pad}{k}: []")
            elif isinstance(v, Mapping):
                lines.append(f"{pad}{k}: {{}}")
            else:
                lines.append(f"{pad}{k}: {_yaml_scalar(v)}")
        return "\n".join(lines)
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, Mapping) and item:
                items = list(item.items())
                fk, fv = items[0]
                if isinstance(fv, (Mapping, list)) and fv:
                    lines.append(f"{pad}- {fk}:")
                    lines.append(odcs_to_yaml(fv, indent=indent + 4))
                else:
                    lines.append(f"{pad}- {fk}: {_yaml_scalar(fv)}")
                for k, v in items[1:]:
                    if isinstance(v, (Mapping, list)) and v:
                        lines.append(f"{pad}  {k}:")
                        lines.append(odcs_to_yaml(v, indent=indent + 4))
                    elif isinstance(v, list):
                        lines.append(f"{pad}  {k}: []")
                    else:
                        lines.append(f"{pad}  {k}: {_yaml_scalar(v)}")
            elif isinstance(item, list):
                lines.append(f"{pad}- {json.dumps(item, ensure_ascii=False)}")
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return "\n".join(lines)
    return f"{pad}{_yaml_scalar(value)}"


def build_openlineage_column_facet(
    sql: str,
    *,
    namespace: str,
    output_dataset: str,
    producer: str = "https://github.com/kostas221/data-incident-investigator",
    schema: dict[str, dict[str, str]] | None = None,
    dialect: str = "duckdb",
) -> dict[str, Any]:
    """Emit an OpenLineage ColumnLineageDatasetFacet (1-2-0) from SQLGlot column lineage."""
    lineage_map = extract_column_lineage_map(sql, schema=schema, dialect=dialect)
    fields: dict[str, Any] = {}
    for out_col, sources in sorted(lineage_map.items()):
        input_fields = []
        for src in sources:
            if "." in src:
                tbl, col = src.rsplit(".", 1)
                input_fields.append({"namespace": namespace, "name": tbl, "field": col.strip('"')})
        fields[out_col] = {
            "inputFields": input_fields,
            "transformationDescription": "sqlglot_column_lineage",
        }
    return {
        "dataset": {"namespace": namespace, "name": output_dataset},
        "facets": {
            "columnLineage": {
                "_producer": producer,
                "_schemaURL": OPENLINEAGE_COLUMN_LINEAGE_SCHEMA,
                "fields": fields,
            }
        },
    }
