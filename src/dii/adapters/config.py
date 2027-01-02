"""Declarative incident/pipeline configuration (replaces hardcoded STAGES/JOINS in production)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

_SQL_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SQL_RELATION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_TZ_SAFE = re.compile(r"^[A-Za-z0-9_./+-]{1,64}$")
_SQL_UNSAFE_FRAG = re.compile(r"(;|--|\b(?:drop|delete|insert|update|alter|create|attach|copy)\b)", re.IGNORECASE)


def _check_ident(value: str, label: str) -> str:
    if not _SQL_IDENT.match(value):
        raise ValueError(f"invalid SQL identifier for {label}: {value!r}")
    return value


def _check_relation(value: str, label: str) -> str:
    if not _SQL_RELATION.match(value):
        raise ValueError(f"invalid SQL relation for {label}: {value!r}")
    return value


def _check_sql_expr(value: str, label: str) -> str:
    if not value.strip() or _SQL_UNSAFE_FRAG.search(value):
        raise ValueError(f"unsafe SQL fragment for {label}: {value!r}")
    return value


class StageSpec(BaseModel):
    name: str
    relation: str
    measure_column: str
    date_column: str = "business_date"

    @field_validator("name", "measure_column", "date_column")
    @classmethod
    def _val_ident(cls, v: str, info) -> str:
        return _check_ident(v, info.field_name)

    @field_validator("relation")
    @classmethod
    def _val_relation(cls, v: str) -> str:
        return _check_relation(v, "relation")


class JoinSpec(BaseModel):
    model: str
    upstream: str
    lookup: str
    row_key: str
    candidate_keys: list[str] = Field(min_length=1)

    @field_validator("model", "row_key")
    @classmethod
    def _val_ident(cls, v: str, info) -> str:
        return _check_ident(v, info.field_name)

    @field_validator("upstream", "lookup")
    @classmethod
    def _val_relation(cls, v: str, info) -> str:
        return _check_relation(v, info.field_name)

    @field_validator("candidate_keys")
    @classmethod
    def _val_keys(cls, v: list[str]) -> list[str]:
        return [_check_ident(k, "candidate_keys") for k in v]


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
    source_control_measure_column: str = "net_revenue_cents"
    raw_orders_table: str = "raw.orders"
    raw_measure_sql: str = "gross_cents - refund_cents"
    raw_filter_sql: str = "status = 'completed'"
    raw_timestamp_column: str = "ordered_at"
    date_column: str = "business_date"
    calibration_tolerance_bps: int = Field(default=0, ge=0, le=5000)
    stages: list[StageSpec] = Field(min_length=1)
    joins: list[JoinSpec] = Field(default_factory=list)
    routing: list[RoutingRule] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def _val_tz(cls, v: str) -> str:
        if not _TZ_SAFE.match(v):
            raise ValueError(f"invalid timezone: {v!r}")
        return v

    @field_validator("source_control_table", "raw_orders_table")
    @classmethod
    def _val_tables(cls, v: str, info) -> str:
        return _check_relation(v, info.field_name)

    @field_validator("source_control_measure_column", "raw_timestamp_column", "date_column")
    @classmethod
    def _val_cols(cls, v: str, info) -> str:
        return _check_ident(v, info.field_name)

    @field_validator("raw_measure_sql", "raw_filter_sql")
    @classmethod
    def _val_exprs(cls, v: str, info) -> str:
        return _check_sql_expr(v, info.field_name)

    def stage_map(self) -> dict[str, tuple[str, str]]:
        return {s.name: (s.relation, s.measure_column) for s in self.stages}

    def stage_date_column(self, stage_name: str) -> str:
        for s in self.stages:
            if s.name == stage_name:
                return s.date_column
        return self.date_column

    def model_measures(self) -> dict[str, str]:
        stages = self.stage_map()
        loaded_rel, loaded_measure = stages["loaded"] if "loaded" in stages else (self.stages[0].relation, self.stages[0].measure_column)
        loaded_model = loaded_rel.split(".")[-1]
        return {
            loaded_model: loaded_measure,
            **{name: measure for name, (_, measure) in stages.items() if name != "loaded"},
        }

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
