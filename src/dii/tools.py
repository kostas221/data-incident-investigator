"""The six investigation tools. The same functions serve every architecture (single agent, workers).

Every call returns an observation plus the `evidence_ids` behind it. Periods default to the alert's
baseline and current periods. Each period is its own evidence record, so the evaluator can check that
a claim cites exactly the report's periods.

    {"tool": ..., "status": "ok" | "no_data" | "error", "evidence_ids": [...],
     "observation": {...}, "missing": [...], "errors": [...]}
"""

from __future__ import annotations

from dii.evidence import Evidence, Investigation

TOOL_SPECS = [
    {
        "name": "compare_metric",
        "description": "At which stage and in which period does the difference appear? Returns the metric "
                       "at every stage (loaded, int_orders_with_store, fct_daily_revenue) per period, and "
                       "the change between periods per stage.",
        "input_schema": {"type": "object", "properties": {
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
    {
        "name": "check_source_totals",
        "description": "Do the loaded orders agree with the independent source control total? "
                       "Returns control, loaded and gap per period; no_data if the control total is missing.",
        "input_schema": {"type": "object", "properties": {
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
    {
        "name": "check_raw_load",
        "description": "Does raw.orders (before staging SQL) match the independent source control total? "
                       "Directly isolates true ingestion load_loss from staging SQL bugs.",
        "input_schema": {"type": "object", "properties": {
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
    {
        "name": "inspect_staging",
        "description": "Does main.stg_orders match raw.orders under the authoritative metric definition "
                       "(completed only, net = gross - refund, Europe/Athens date)? Separates staging SQL "
                       "bugs from upstream load loss.",
        "input_schema": {"type": "object", "properties": {
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
    {
        "name": "inspect_join",
        "description": "Which rows did the model's JOIN drop or duplicate, and what are they worth? Also "
                       "shows which candidate join key would have kept the dropped rows.",
        "input_schema": {"type": "object", "required": ["model"], "properties": {
            "model": {"type": "string"},
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
    {
        "name": "get_lineage_and_runs",
        "description": "What does the model depend on, what depends on it, and which dbt run produced it?",
        "input_schema": {"type": "object", "required": ["model"], "properties": {"model": {"type": "string"}}},
    },
    {
        "name": "get_model_diff",
        "description": "What changed between the two SQL versions of the model, and when was it deployed?",
        "input_schema": {"type": "object", "required": ["model"], "properties": {"model": {"type": "string"}}},
    },
    {
        "name": "compare_model_versions",
        "description": "What difference do the before and after SQL of the model produce on the same data?",
        "input_schema": {"type": "object", "required": ["model"], "properties": {
            "model": {"type": "string"},
            "periods": {"type": "array", "items": {"type": "string", "format": "date"}}}},
    },
]


def _status(evs: list[Evidence]) -> str:
    states = {e.status for e in evs}
    if "error" in states:
        return "error"
    if "no_data" in states:
        return "no_data"
    return "ok"


def _wrap(tool: str, evs: list[Evidence], observation: dict) -> dict:
    return {
        "tool": tool,
        "status": _status(evs),
        "evidence_ids": [e.evidence_id for e in evs],
        "observation": observation,
        "missing": sorted({m for e in evs for m in e.missing}),
        "errors": [f"{e.evidence_id}: {e.error}" for e in evs if e.error],
    }


class Toolbox:
    def __init__(self, inv: Investigation):
        self.inv = inv
        alert = inv.case["alert"]
        self.default_periods = [alert["baseline_period"], alert["current_period"]]

    def call(self, name: str, args: dict | None = None) -> dict:
        if name not in {s["name"] for s in TOOL_SPECS}:
            return {"tool": name, "status": "error", "evidence_ids": [], "observation": {},
                    "missing": [], "errors": [f"unknown tool {name}"]}
        return getattr(self, name)(**(args or {}))

    def _periods(self, periods: list[str] | None) -> list[str]:
        return list(periods or self.default_periods)

    def compare_metric(self, periods: list[str] | None = None) -> dict:
        periods = self._periods(periods)
        evs = [self.inv.stage_totals(p) for p in periods]
        by_period = {e.period: {s: v["cents"] for s, v in e.result.get("stages", {}).items()} for e in evs}
        obs = {"by_period": by_period, "evidence_by_period": {e.period: e.evidence_id for e in evs}}
        if len(periods) == 2 and all(e.status == "ok" for e in evs):
            a, b = by_period[periods[0]], by_period[periods[1]]
            change = {s: b[s] - a[s] for s in a}
            obs["change_by_stage"] = change
            prev, first = 0, None
            for s, c in change.items():  # STAGES order = lineage order
                if c != prev and first is None:
                    first = s
                prev = c
            obs["first_stage_where_change_appears"] = first
        return _wrap("compare_metric", evs, obs)

    def check_source_totals(self, periods: list[str] | None = None) -> dict:
        evs = [self.inv.source_totals(p) for p in self._periods(periods)]
        return _wrap("check_source_totals", evs, {
            e.period: {**e.result, "evidence_id": e.evidence_id, "status": e.status} for e in evs})

    def check_raw_load(self, periods: list[str] | None = None) -> dict:
        evs = [self.inv.raw_load_totals(p) for p in self._periods(periods)]
        return _wrap("check_raw_load", evs, {
            e.period: {**e.result, "evidence_id": e.evidence_id, "status": e.status} for e in evs})

    def inspect_staging(self, periods: list[str] | None = None) -> dict:
        evs = [self.inv.staging_reconciliation(p) for p in self._periods(periods)]
        return _wrap("inspect_staging", evs, {
            e.period: {**e.result, "evidence_id": e.evidence_id, "status": e.status} for e in evs})

    def inspect_join(self, model: str, periods: list[str] | None = None) -> dict:
        evs = [self.inv.join_inspection(model, p) for p in self._periods(periods)]
        return _wrap("inspect_join", evs, {
            e.period: {**e.result, "evidence_id": e.evidence_id, "status": e.status} for e in evs})

    def get_lineage_and_runs(self, model: str) -> dict:
        e = self.inv.lineage(model)
        return _wrap("get_lineage_and_runs", [e], e.result)

    def get_model_diff(self, model: str) -> dict:
        e = self.inv.model_diff(model)
        return _wrap("get_model_diff", [e], e.result)

    def compare_model_versions(self, model: str, periods: list[str] | None = None) -> dict:
        evs = [self.inv.version_comparison(model, p) for p in self._periods(periods)]
        return _wrap("compare_model_versions", evs, {
            e.period: {**e.result, "evidence_id": e.evidence_id, "status": e.status} for e in evs})
