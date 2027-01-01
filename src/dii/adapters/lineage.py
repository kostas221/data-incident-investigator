"""dbt v2.0 (Fusion) manifest lineage and MetricFlow semantic contract readers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class MetricContract(BaseModel):
    """Executable contract mirroring dbt MetricFlow / semantic layer definitions."""

    name: str
    description: str = ""
    currency: str = "EUR"
    timezone: str = "Europe/Athens"
    grain: str = "day"
    measure: str = "net_revenue_cents"
    filter_sql: str = "status = 'completed'"
    refund_attribution: str = "order_date"
    source_control_table: str = "source_control.daily_totals"
    tags: list[str] = Field(default_factory=list)

    @classmethod
    def from_yaml(cls, path: Path | str) -> MetricContract:
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def dbt_v2_column_lineage(manifest_path: Path | str, model_name: str) -> dict[str, Any]:
    """Extract model graph + dbt v2 static column lineage metadata (when present in manifest.json)."""
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    nodes = manifest.get("nodes", {})
    uid = next((u for u, n in nodes.items() if n.get("name") == model_name), None)
    if uid is None:
        raise ValueError(f"model {model_name!r} not found in {manifest_path}")
    node = nodes[uid]
    columns_out = {}
    for col_name, col_meta in (node.get("columns") or {}).items():
        columns_out[col_name] = {
            "data_type": col_meta.get("data_type"),
            "description": col_meta.get("description", ""),
            "meta": col_meta.get("meta", {}),
            "lineage": col_meta.get("lineage") or col_meta.get("depends_on"),
        }
    return {
        "unique_id": uid,
        "dbt_version": manifest.get("metadata", {}).get("dbt_version"),
        "relation_name": node.get("relation_name"),
        "materialized": node.get("config", {}).get("materialized"),
        "parents": sorted(manifest.get("parent_map", {}).get(uid, [])),
        "children": sorted(manifest.get("child_map", {}).get(uid, [])),
        "columns": columns_out,
        "static_analysis_mode": node.get("config", {}).get("static_analysis"),
        "checksum": (node.get("checksum") or {}).get("checksum"),
    }
