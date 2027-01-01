"""Tests for Phase 2 (sqlglot AST diff, staging checks, compound claims) and Phase 3 (eval stats, held-out split)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from dii import eval as ev_mod
from dii.baseline import investigate_case
from dii.builder import build_case
from dii.claims import Claim, Report, evaluate, render
from dii.evidence import Investigation, sql_diff
from dii.grading import grade, load_solution

ROOT = Path(__file__).resolve().parents[1]
SPECS_EVAL = ROOT / "scenarios" / "specs_eval"
BASE, CUR = "2026-11-23", "2026-11-30"
INT, FCT = "int_orders_with_store", "fct_daily_revenue"


@pytest.fixture(scope="module")
def built_eval(tmp_path_factory):
    root = tmp_path_factory.mktemp("build_eval")
    cases, solutions = root / "cases", root / "solutions"
    for spec in sorted(SPECS_EVAL.glob("case_10*.json")):
        build_case(spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


# -- sqlglot AST diff ------------------------------------------------------------------------------------


def test_sql_diff_ast_cases():
    b_join = "select o.id from {{ ref('stg_orders') }} o inner join {{ ref('stg_stores') }} s on o.store_id = s.store_id"
    a_join = "select o.id from {{ ref('stg_orders') }} o left join {{ ref('stg_stores') }} s on o.store_code = s.store_code"
    assert sql_diff(b_join, a_join)["join_only"] is True

    # Formatting / comment-only change is NOT a join change
    assert sql_diff(b_join, "/* note */\n" + b_join.upper())["join_only"] is False

    # WHERE ... AND change is NOT a join change
    b_where = b_join + " where o.net_cents > 0 and o.store_id > 0"
    a_where = b_join + " where o.net_cents > 100 and o.store_id > 0"
    assert sql_diff(b_where, a_where)["join_only"] is False


# -- held-out eval suite solved by deterministic baseline ------------------------------------------------


@pytest.mark.parametrize("case_id", [f"case_10{i}" for i in range(1, 7)])
def test_heldout_eval_cases_solved_by_baseline(built_eval, case_id):
    cases, solutions = built_eval
    report, evidence, case, sha = investigate_case(cases / case_id)
    ev = evaluate(report, evidence, case, sha)
    g = grade(ev, load_solution(solutions, case_id))
    assert g["success"], (case_id, g, [(v.claim, v.accepted, v.reasons) for v in ev.verdicts])


def test_staging_change_rendered_in_greek(built_eval):
    cases, _ = built_eval
    report, evidence, case, sha = investigate_case(cases / "case_101")
    text = render(evaluate(report, evidence, case, sha), case["alert"])
    assert "raw.orders != stg_orders" in text


def test_rejects_two_sql_change_claims_on_same_stage(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_001") as inv:
        diff = inv.model_diff(INT).evidence_id
        vc = [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)]
        r = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
            [
                Claim("pipeline_join_change", INT, None, [diff, *vc]),
                Claim("pipeline_change", INT, None, vc),
            ],
        )
        ev = evaluate(r, inv.evidence, inv.case, inv.snapshot_sha256)
    assert [v.accepted for v in ev.verdicts] == [True, False]
    assert "already has an accepted SQL change claim" in ev.verdicts[1].reasons[0]


def test_generalized_insufficient_evidence_for_non_loaded_stage(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_004") as inv:
        missing_vc = [inv.version_comparison(FCT, p).evidence_id for p in (BASE, CUR)]
        missing_name = inv.evidence[missing_vc[0]].missing[0]
        r = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
            [Claim("insufficient_evidence", FCT, None, missing_vc,
                   missing_observation=missing_name,
                   compatible_explanations=["pipeline_change", "no_change"])],
        )
        ev = evaluate(r, inv.evidence, inv.case, inv.snapshot_sha256)
    assert ev.verdicts[0].accepted, ev.verdicts[0].reasons
    assert ev.verdicts[0].proof == "named_missing_observation"


# -- eval harness statistical rigor, baseline mode, and resume -------------------------------------------


def test_pass_metrics_and_paired_bootstrap():
    assert ev_mod.pass_at_k([True, False, False], 2) == pytest.approx(2 / 3)
    assert ev_mod.pass_hat_k([True, True, False], 2) == pytest.approx(1 / 3)
    assert ev_mod.pass_hat_k([True, True, True], 3) == 1.0
    a = {f"c{i}": [0.0, 0.0] for i in range(10)}
    b = {f"c{i}": [1.0, 1.0] for i in range(10)}
    ci = ev_mod.paired_bootstrap_ci(a, b, resamples=2000, seed=7)
    assert ci["delta"] == 1.0 and ci["significant"] is True
    tie = ev_mod.paired_bootstrap_ci(b, b, resamples=500, seed=7)
    assert tie["delta"] == 0.0 and tie["significant"] is False


def test_eval_split_has_six_new_families_and_no_overlap():
    chosen = ev_mod.select_cases("eval", None)
    assert [s["case_id"] for s in chosen] == [f"case_10{i}" for i in range(1, 7)]
    assert len({s["family"] for s in chosen}) == 6


def test_eval_baseline_and_resume(built_eval, tmp_path):
    cases, solutions = built_eval
    specs = ev_mod.select_cases("eval", None)
    out = tmp_path / "eval_out"
    args = argparse.Namespace(
        cases_dir=cases, solutions=solutions, max_total_tokens=150_000,
        max_cost_usd=1.0, max_eval_cost_usd=None, worker_timeout=30, resume=False,
    )
    meta = {"label": "b", "split": "eval", "cases": [s["case_id"] for s in specs],
            "attempts": 1, "llm": {"model": "baseline"}, "git": ev_mod.git_provenance(), "freeze": "test"}
    rows1 = ev_mod.execute([(s, "baseline", 1) for s in specs[:3]], None, out, args, None, meta)
    assert len(rows1) == 3 and all(r["success"] and r["cost_usd"] == 0.0 for r in rows1)

    args.resume = True
    rows2 = ev_mod.execute([(s, "baseline", 1) for s in specs], None, out, args, None, meta)
    assert len(rows2) == 6 and all(r["success"] for r in rows2)
    s = ev_mod.write_summary(out, rows2, meta)
    assert s["per_arch"]["baseline"]["pass_hat_k"] == 1.0
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "pass^k" in md
    assert "git:" in md
