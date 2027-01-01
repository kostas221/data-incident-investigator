"""Declarative incident/pipeline configuration (replaces hardcoded STAGES/JOINS in production)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class StageSpec(BaseModel):
    name: str
    relation: str
    measure_column: str
    date_column: str = "business_date"


class JoinSpec(BaseModel):
    model: str
    upstream: str
    lookup: str
    row_key: str
    candidate_keys: list[str] = Field(min_length=1)


class RoutingRule(BaseModel):
    claim_type: str
    owner_team: str
    channel: str = "#data-incidents"
    severity: str = "high"


class IncidentConfig(BaseModel):
    metric: str
    currency: str = "EUR"
    timezone: str = "Europe/Athens"
    source_control_table: str = "source_control.daily_totals"
    raw_orders_table: str = "raw.orders"
    stages: list[StageSpec] = Field(min_length=1)
    joins: list[JoinSpec] = Field(default_factory=list)
    routing: list[RoutingRule] = Field(default_factory=list)

    def stage_map(self) -> dict[str, tuple[str, str]]:
        return {s.name: (s.relation, s.measure_column) for s in self.stages}

    def join_map(self) -> dict[str, dict]:
        return {
            j.model: {
                "upstream": j.upstream,
                "lookup": j.lookup,
                "row_key": j.row_key,
                "keys": list(j.candidate_keys),
            }
            for j in self.joins
        }


def default_config() -> IncidentConfig:
    """Default configuration matching the built-in e-commerce dbt project."""
    return IncidentConfig(
        metric="daily_net_revenue",
        currency="EUR",
        timezone="Europe/Athens",
        stages=[
            StageSpec(name="loaded", relation="main.stg_orders", measure_column="net_cents"),
            StageSpec(name="int_orders_with_store", relation="main.int_orders_with_store", measure_column="net_cents"),
            StageSpec(name="fct_daily_revenue", relation="main.fct_daily_revenue", measure_column="net_revenue_cents"),
        ],
        joins=[
            JoinSpec(
                model="int_orders_with_store",
                upstream="main.stg_orders",
                lookup="main.stg_stores",
                row_key="order_id",
                candidate_keys=["store_id", "store_code"],
            )
        ],
        routing=[
            RoutingRule(claim_type="pipeline_join_change", owner_team="analytics_engineering", channel="#analytics-eng", severity="high"),
            RoutingRule(claim_type="pipeline_change", owner_team="analytics_engineering", channel="#analytics-eng", severity="high"),
            RoutingRule(claim_type="staging_change", owner_team="analytics_engineering", channel="#analytics-eng", severity="high"),
            RoutingRule(claim_type="load_loss", owner_team="data_platform", channel="#data-platform", severity="high"),
            RoutingRule(claim_type="join_duplication", owner_team="dimension_owner", channel="#data-quality", severity="high"),
            RoutingRule(claim_type="source_change", owner_team="business_owner", channel="#revenue-ops", severity="medium"),
            RoutingRule(claim_type="insufficient_evidence", owner_team="source_ledger_owner", channel="#data-incidents", severity="medium"),
        ],
    )


def load_incident_config(path: Path | str) -> IncidentConfig:
    """Load an IncidentConfig from YAML or JSON with strict Pydantic validation."""
    p = Path(path)
    raw = p.read_text(encoding="utf-8")
    data = json.loads(raw) if p.suffix.lower() == ".json" else yaml.safe_load(raw)
    return IncidentConfig.model_validate(data)
