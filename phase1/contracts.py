"""Versioned contracts for the local daily additive-metric runner."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo


class ContractError(ValueError):
    """Invalid or inconsistent inputs. No attribution may be published."""


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z_][a-z0-9_]*", value):
        raise ContractError(f"Invalid identifier: {value!r}")
    return value


def relation(value: str) -> str:
    if not isinstance(value, str):
        raise ContractError("Expected a relation name")
    parts = value.split(".")
    if len(parts) != 2:
        raise ContractError("Relations require schema and table names")
    return ".".join(f'"{identifier(part)}"' for part in parts)


def cents(value: object) -> int:
    if type(value) is not int:
        raise ContractError(f"Expected integer cents, got {value!r}")
    return value


def json_object(raw: bytes) -> dict:
    def unique_fields(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ContractError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result

    value = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ContractError("Expected a JSON object")
    return value


def period(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ContractError(f"Expected YYYY-MM-DD, got {value!r}")
    return parsed


def instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ContractError("An explicit time zone offset is required")
    return parsed


@dataclass(frozen=True)
class RemediationPolicy:
    allowed_join_columns: tuple[str, ...]
    row_diff_reason: str
    singular_failure_reason: str

    @classmethod
    def from_dict(cls, raw: object) -> RemediationPolicy:
        if not isinstance(raw, dict):
            raise ContractError("remediation_policy must be a JSON object")
        expected_keys = {"allowed_join_columns", "row_diff_reason", "singular_failure_reason"}
        if set(raw) != expected_keys:
            raise ContractError(f"remediation_policy must contain exact keys: {sorted(expected_keys)}")
        cols = raw["allowed_join_columns"]
        if not isinstance(cols, list) or not cols:
            raise ContractError("allowed_join_columns must be a non-empty JSON array")
        clean_cols = tuple(identifier(c) for c in cols)
        if len(set(clean_cols)) != len(clean_cols):
            raise ContractError("allowed_join_columns must contain distinct identifiers")
        return cls(
            allowed_join_columns=clean_cols,
            row_diff_reason=identifier(raw["row_diff_reason"]),
            singular_failure_reason=identifier(raw["singular_failure_reason"]),
        )


@dataclass(frozen=True)
class ProjectSpec:
    schema_version: int
    project_id: str
    dbt_project: str
    metric: str
    currency: str
    timezone: str
    period_column: str
    amount_column: str
    business_key: tuple[str, ...]
    expected_relation: str
    observed_relation: str
    metric_relation: str
    metric_amount_column: str
    contract: str
    eligible_rows: str
    model_inputs: tuple[str, ...]
    loaded_relation: str
    loaded_at_column: str
    source_relation: str | None
    source_recorded_at_column: str
    source_count_column: str
    additional_load_checks: tuple[tuple[str, str], ...] = ()
    remediation_policy: RemediationPolicy | None = None

    @classmethod
    def load(cls, raw: bytes) -> ProjectSpec:
        fields = json_object(raw)
        for key in ("business_key", "model_inputs"):
            if not isinstance(fields.get(key), list):
                raise ContractError(f"{key} must be a JSON array")
            fields[key] = tuple(fields[key])
        if "additional_load_checks" in fields:
            checks = fields["additional_load_checks"]
            if not isinstance(checks, list) or any(
                not isinstance(check, list) or len(check) != 2 for check in checks
            ):
                raise ContractError("additional_load_checks must contain [relation, timestamp_column] pairs")
            fields["additional_load_checks"] = tuple(tuple(check) for check in checks)
        if "remediation_policy" in fields and fields["remediation_policy"] is not None:
            fields["remediation_policy"] = RemediationPolicy.from_dict(fields["remediation_policy"])
        try:
            return cls(**fields)
        except TypeError as exc:
            raise ContractError(f"Invalid ProjectSpec fields: {exc}") from exc

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ContractError("Unsupported ProjectSpec version")
        if self.contract not in (
            "preserve_one_row_date_and_amount_per_eligible_order",
            "preserve_one_row_date_and_amount_per_business_key",
        ) or self.eligible_rows != "all_rows_in_expected_relation":
            raise ContractError("Unsupported row-preservation or eligibility contract")
        if not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ContractError("Expected a three-letter currency code")
        ZoneInfo(self.timezone)
        for name in (self.project_id, self.dbt_project, self.metric, self.period_column, self.amount_column,
                     self.metric_amount_column, self.loaded_at_column, self.source_recorded_at_column,
                     self.source_count_column, *self.business_key):
            identifier(name)
        if not self.business_key or len({*self.business_key, self.period_column, self.amount_column}) != len(self.business_key) + 2:
            raise ContractError("Business keys, period and amount must use distinct columns")
        for value in (self.expected_relation, self.observed_relation, self.metric_relation,
                      self.loaded_relation, *self.model_inputs):
            relation(value)
        if self.source_relation is not None:
            relation(self.source_relation)
        for value, column in self.additional_load_checks:
            relation(value)
            identifier(column)
        if len(set(self.model_inputs)) != len(self.model_inputs) or self.expected_relation not in self.model_inputs:
            raise ContractError("Expected relation must be one of the distinct model inputs")
        if len({value.split(".")[1] for value in self.model_inputs}) != len(self.model_inputs):
            raise ContractError("Model input names must be distinct across schemas")
        if (len({self.observed_relation, self.metric_relation, *self.model_inputs}) != len(self.model_inputs) + 2
                or len({self.period_column, self.metric_amount_column, self.source_recorded_at_column,
                        self.source_count_column}) != 4):
            raise ContractError("Duplicate model relations or metric/source columns")


def case_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ContractError("Case file must be inside the registered case directory")
    return path
