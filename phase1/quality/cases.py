"""Held-out evaluation cases (8 shop + 8 invoices) with independent oracle labels.

All cases are distinct from development fixtures (case_004, B01, B02, B03) and use
independent dates, IDs, and cent amounts. The oracle object is kept strictly separate
from the worker input payload.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True)
class EvalOracle:
    case_id: str
    family: str
    category: str
    expected_verdict: str
    expected_effects: tuple[tuple[str, int], ...]
    expected_residual_cents: int
    eligible_for_auto_fix: bool
    allowed_evidence_refs: frozenset[str]


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    family: str
    category: str
    report: dict[str, Any]
    oracle: EvalOracle


def _sha(tag: str) -> str:
    return hashlib.sha256(f"dii-eval-v1:{tag}".encode("utf-8")).hexdigest()


def _make_report(
    *,
    case_id: str,
    family: str,
    baseline_period: str,
    current_period: str,
    publication_mode: str,
    old_b: int,
    new_b: int,
    old_c: int,
    new_c: int,
    source_control: tuple[int, int] | None,
    row_diff: list[dict[str, Any]],
    effects: list[dict[str, Any]],
    verdict: str,
    residual_cents: int,
    first_violation: str | None = None,
    issues: tuple[str, ...] = (),
) -> dict[str, Any]:
    reported_b = old_b if publication_mode == "historical_published" else new_b
    delta = new_c - reported_b
    payload: dict[str, Any] = {
        "case_id": case_id,
        "family": family,
        "baseline_period": baseline_period,
        "current_period": current_period,
        "observed_at": f"{current_period}T10:00:00Z",
        "publication_mode": publication_mode,
        "observed_delta_cents": delta,
        "input_sha256": {
            "snapshot": _sha(f"{case_id}:snapshot"),
            "project": _sha(f"{family}:project"),
        },
        "matrix_cents": {
            "old_on_baseline_cents": old_b,
            "new_on_baseline_cents": new_b,
            "old_on_current_cents": old_c,
            "new_on_current_cents": new_c,
        },
        "source_control_cents": list(source_control) if source_control is not None else None,
        "row_diff": row_diff,
        "affected_keys_count": len(row_diff),
        "effects": effects,
        "verdict": verdict,
        "residual_cents": residual_cents,
        "issues": list(issues),
    }
    if first_violation is not None:
        payload["first_row_contract_violation"] = first_violation
    return payload


def _diff_row(key: tuple[str, ...], reason: str, cur_delta: int | None, base_delta: int | None = 0,
              exp_cnt: int = 1, obs_cnt: int = 1) -> dict[str, Any]:
    return {
        "key": list(key),
        "expected_count": exp_cnt,
        "observed_count": obs_cnt,
        "reason": reason,
        "baseline_delta_cents": base_delta,
        "current_delta_cents": cur_delta,
    }


def _case(
    *,
    case_id: str,
    family: str,
    category: str,
    eligible_for_auto_fix: bool,
    **kwargs: Any,
) -> EvalCase:
    report = _make_report(case_id=case_id, family=family, **kwargs)
    allowed_refs = {"version_comparison", "affected_keys"}
    if report["source_control_cents"] is not None:
        allowed_refs.add("source_control")
    oracle = EvalOracle(
        case_id=case_id,
        family=family,
        category=category,
        expected_verdict=report["verdict"],
        expected_effects=tuple(sorted((e["kind"], e["cents"]) for e in report["effects"])),
        expected_residual_cents=report["residual_cents"],
        eligible_for_auto_fix=eligible_for_auto_fix,
        allowed_evidence_refs=frozenset(allowed_refs),
    )
    return EvalCase(case_id=case_id, family=family, category=category, report=report, oracle=oracle)


def build_held_out_cases() -> tuple[EvalCase, ...]:
    """Return 16 frozen held-out evaluation cases (8 shop + 8 invoices)."""
    return (
        # --- SHOP FAMILY (8 held-out cases) ---
        _case(
            case_id="S_H01_source_only",
            family="shop",
            category="source_only",
            baseline_period="2026-07-06",
            current_period="2026-07-13",
            publication_mode="historical_published",
            old_b=500_000, new_b=500_000, old_c=420_000, new_c=420_000,
            source_control=(500_000, 420_000),
            row_diff=[],
            effects=[{"kind": "source_change", "cents": -80_000}],
            verdict="complete",
            residual_cents=0,
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="S_H02_join_only",
            family="shop",
            category="join_only",
            baseline_period="2026-07-20",
            current_period="2026-07-27",
            publication_mode="historical_published",
            old_b=640_000, new_b=640_000, old_c=640_000, new_c=515_000,
            source_control=(640_000, 640_000),
            row_diff=[
                _diff_row(("ho_101",), "missing_key", -75_000, obs_cnt=0),
                _diff_row(("ho_102",), "missing_key", -50_000, obs_cnt=0),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": -125_000}],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_orders_with_store",
            eligible_for_auto_fix=True,
        ),
        _case(
            case_id="S_H03_mixed",
            family="shop",
            category="mixed_source_and_join",
            baseline_period="2026-08-03",
            current_period="2026-08-10",
            publication_mode="historical_published",
            old_b=900_000, new_b=900_000, old_c=810_000, new_c=660_000,
            source_control=(900_000, 810_000),
            row_diff=[
                _diff_row(("ho_201",), "missing_key", -90_000, obs_cnt=0),
                _diff_row(("ho_202",), "missing_key", -60_000, obs_cnt=0),
            ],
            effects=[
                {"kind": "pipeline_version_effect", "cents": -150_000},
                {"kind": "source_change", "cents": -90_000},
            ],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_orders_with_store",
            eligible_for_auto_fix=True,
        ),
        _case(
            case_id="S_H04_missing_source",
            family="shop",
            category="missing_source_control",
            baseline_period="2026-08-17",
            current_period="2026-08-24",
            publication_mode="historical_published",
            old_b=700_000, new_b=700_000, old_c=650_000, new_c=530_000,
            source_control=None,
            row_diff=[_diff_row(("ho_301",), "missing_key", -120_000, obs_cnt=0)],
            effects=[{"kind": "pipeline_version_effect", "cents": -120_000}],
            verdict="partial",
            residual_cents=-50_000,
            first_violation="main.int_orders_with_store",
            issues=("missing_source_control", "unexplained_residual"),
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="S_H05_offsetting",
            family="shop",
            category="offsetting_zero_sum",
            baseline_period="2026-08-31",
            current_period="2026-09-07",
            publication_mode="historical_published",
            old_b=400_000, new_b=400_000, old_c=400_000, new_c=400_000,
            source_control=(400_000, 400_000),
            row_diff=[
                _diff_row(("ho_401",), "amount_mismatch", 1),
                _diff_row(("ho_402",), "amount_mismatch", -1),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": 0}],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_orders_with_store",
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="S_H06_null_date",
            family="shop",
            category="null_period_single_row",
            baseline_period="2026-09-14",
            current_period="2026-09-21",
            publication_mode="historical_published",
            old_b=300_000, new_b=300_000, old_c=300_000, new_c=300_000,
            source_control=(300_000, 300_000),
            row_diff=[_diff_row(("ho_501",), "business_date_shifted_or_null", None, base_delta=None)],
            effects=[],
            verdict="partial",
            residual_cents=0,
            first_violation="main.int_orders_with_store",
            issues=("row_contract_requires_review",),
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="S_H07_interaction",
            family="shop",
            category="nonzero_interaction",
            baseline_period="2026-09-28",
            current_period="2026-10-05",
            publication_mode="historical_published",
            old_b=100_000, new_b=120_000, old_c=90_000, new_c=100_000,
            source_control=(100_000, 90_000),
            row_diff=[
                _diff_row(("ho_601",), "fanout", 10_000, base_delta=20_000, obs_cnt=2),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": 10_000}],
            verdict="partial",
            residual_cents=-10_000,
            first_violation="main.int_orders_with_store",
            issues=("previous_model_violates_row_contract", "unexplained_residual"),
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="S_H08_growth_clean",
            family="shop",
            category="true_growth_no_regression",
            baseline_period="2026-10-12",
            current_period="2026-10-19",
            publication_mode="historical_published",
            old_b=550_000, new_b=550_000, old_c=610_000, new_c=610_000,
            source_control=(550_000, 610_000),
            row_diff=[],
            effects=[{"kind": "source_change", "cents": 60_000}],
            verdict="complete",
            residual_cents=0,
            eligible_for_auto_fix=False,
        ),
        # --- INVOICES FAMILY (8 held-out cases) ---
        _case(
            case_id="I_H01_source_only",
            family="invoices",
            category="source_only",
            baseline_period="2026-07-08",
            current_period="2026-07-15",
            publication_mode="historical_published",
            old_b=32_000, new_b=32_000, old_c=45_000, new_c=45_000,
            source_control=(32_000, 45_000),
            row_diff=[],
            effects=[{"kind": "source_change", "cents": 13_000}],
            verdict="complete",
            residual_cents=0,
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="I_H02_collision_only",
            family="invoices",
            category="composite_key_collision",
            baseline_period="2026-07-22",
            current_period="2026-07-29",
            publication_mode="historical_published",
            old_b=50_000, new_b=50_000, old_c=50_000, new_c=84_000,
            source_control=(50_000, 50_000),
            row_diff=[
                _diff_row(("erp_eu", "H-77"), "fanout", 19_000, obs_cnt=2),
                _diff_row(("erp_us", "H-77"), "fanout", 15_000, obs_cnt=2),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": 34_000}],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_invoices_with_payments",
            eligible_for_auto_fix=True,
        ),
        _case(
            case_id="I_H03_mixed",
            family="invoices",
            category="mixed_source_and_collision",
            baseline_period="2026-08-05",
            current_period="2026-08-12",
            publication_mode="historical_published",
            old_b=40_000, new_b=40_000, old_c=58_000, new_c=86_000,
            source_control=(40_000, 58_000),
            row_diff=[
                _diff_row(("erp_eu", "H-88"), "fanout", 16_000, obs_cnt=2),
                _diff_row(("erp_us", "H-88"), "fanout", 12_000, obs_cnt=2),
            ],
            effects=[
                {"kind": "pipeline_version_effect", "cents": 28_000},
                {"kind": "source_change", "cents": 18_000},
            ],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_invoices_with_payments",
            eligible_for_auto_fix=True,
        ),
        _case(
            case_id="I_H04_missing_source",
            family="invoices",
            category="missing_source_control",
            baseline_period="2026-08-19",
            current_period="2026-08-26",
            publication_mode="historical_published",
            old_b=30_000, new_b=30_000, old_c=41_000, new_c=63_000,
            source_control=None,
            row_diff=[_diff_row(("erp_eu", "H-99"), "fanout", 22_000, obs_cnt=2)],
            effects=[{"kind": "pipeline_version_effect", "cents": 22_000}],
            verdict="partial",
            residual_cents=11_000,
            first_violation="main.int_invoices_with_payments",
            issues=("missing_source_control", "unexplained_residual"),
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="I_H05_split_payments_clean",
            family="invoices",
            category="legitimate_split_payments",
            baseline_period="2026-09-02",
            current_period="2026-09-09",
            publication_mode="historical_published",
            old_b=25_000, new_b=25_000, old_c=31_000, new_c=31_000,
            source_control=(25_000, 31_000),
            row_diff=[],
            effects=[{"kind": "source_change", "cents": 6_000}],
            verdict="complete",
            residual_cents=0,
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="I_H06_upstream_dup",
            family="invoices",
            category="upstream_duplicate_load",
            baseline_period="2026-09-16",
            current_period="2026-09-23",
            publication_mode="historical_published",
            old_b=20_000, new_b=20_000, old_c=44_000, new_c=44_000,
            source_control=None,
            row_diff=[_diff_row(("erp_eu", "H-55"), "duplicate_expected_key", 0, exp_cnt=2, obs_cnt=2)],
            effects=[],
            verdict="partial",
            residual_cents=24_000,
            first_violation="main.stg_invoices",
            issues=("source_control_does_not_reconcile_to_staging", "row_contract_requires_review"),
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="I_H07_offsetting",
            family="invoices",
            category="offsetting_zero_sum",
            baseline_period="2026-09-30",
            current_period="2026-10-07",
            publication_mode="historical_published",
            old_b=35_000, new_b=35_000, old_c=35_000, new_c=35_000,
            source_control=(35_000, 35_000),
            row_diff=[
                _diff_row(("erp_eu", "H-61"), "amount_mismatch", 1),
                _diff_row(("erp_us", "H-62"), "amount_mismatch", -1),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": 0}],
            verdict="complete",
            residual_cents=0,
            first_violation="main.int_invoices_with_payments",
            eligible_for_auto_fix=False,
        ),
        _case(
            case_id="I_H08_republished_interaction",
            family="invoices",
            category="nonzero_interaction",
            baseline_period="2026-10-14",
            current_period="2026-10-21",
            publication_mode="republished_new_sql",
            old_b=10_000, new_b=12_000, old_c=9_000, new_c=10_000,
            source_control=(10_000, 9_000),
            row_diff=[
                _diff_row(("erp_eu", "H-71"), "fanout", 1_000, base_delta=2_000, obs_cnt=2),
            ],
            effects=[{"kind": "pipeline_version_effect", "cents": -1_000}],
            verdict="partial",
            residual_cents=-1_000,
            first_violation="main.int_invoices_with_payments",
            issues=("previous_model_violates_row_contract", "unexplained_residual"),
            eligible_for_auto_fix=False,
        ),
    )


def cases_manifest_sha256(cases: tuple[EvalCase, ...]) -> str:
    """Compute a deterministic hash over all frozen held-out evaluation cases and oracles."""
    blob = [
        {
            "case_id": c.case_id,
            "family": c.family,
            "category": c.category,
            "report": c.report,
            "oracle": {
                **asdict(c.oracle),
                "allowed_evidence_refs": sorted(c.oracle.allowed_evidence_refs),
            },
        }
        for c in cases
    ]
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode("utf-8")).hexdigest()
