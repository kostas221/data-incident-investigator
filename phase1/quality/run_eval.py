"""Phase 12 frozen comparative evaluation runner (offline_simulated).

Runs:
  1. Evaluator self-checks (swapped mechanism, wrong amount, foreign ref, dangerous proposal).
  2. 16 held-out cases (8 shop + 8 invoices) across 4 routes with rotated execution order:
       rules | single | team | adaptive (team_enabled=True)
  3. 7 failure-injection probes against the real orchestration graph & runtime guards.
  4. DuckDB 2.0 mutation-kill controls on the generated singular SQL tests for both projects.
  5. Honest Section 09 routing activation policy decision & Markdown summary table.

All investigation runs use simulated workers (`mode="offline_simulated"`). This provides
engineering verification of routing, verification, reliability, and contract tests — NOT
live LLM accuracy or latency superiority claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
PHASE1 = HERE.parent
if str(PHASE1) not in sys.path:
    sys.path.insert(0, str(PHASE1))

from contracts import ProjectSpec
from dii_v1_1_kit.ast_sql_guard import (
    detect_left_join_null_rejection,
    verify_patch_is_join_only,
)
from dii_v1_1_kit.evidence_visibility import EvidenceRecord, TurnVisibilityGuard
from dii_v1_1_kit.reservations import (
    BudgetExceededError,
    ModelPricing,
    ReservationLedger,
    TokenReservationRequest,
)
from investigation import investigate, offline_provider
from quality.cases import EvalCase, build_held_out_cases, cases_manifest_sha256
from quality.oracle import grade_run, load_labels, self_check_evaluator
from remediation import propose
from runtime_guards import (
    CallStatus,
    ProviderResponse,
    RunHistory,
    guarded_llm_dispatch,
)
from test_generator import generate_singular_test_sql
from verify_case_004 import lock_duckdb_session

ROUTES = ("rules", "single", "team", "adaptive")


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_text(encoding='utf-8').encode()).hexdigest()


def _run_route(case: EvalCase, route: str) -> tuple[dict[str, Any], float]:
    t0 = time.perf_counter()
    if route == "adaptive":
        result, _ = investigate(case.report, "auto", team_enabled=True)
    else:
        result, _ = investigate(case.report, route)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return result, elapsed_ms


def run_failure_injections(mixed_case: EvalCase) -> dict[str, dict[str, Any]]:
    """Run 6 targeted failure injections against the real Phase 06/07 machinery."""
    probes: dict[str, dict[str, Any]] = {}

    # 1. Pipeline worker timeout -> keeps source_change, residual == pipeline delta
    def _timeout_pipe(req):
        if req.assignment.role == "pipeline":
            raise TimeoutError("injected pipeline timeout")
        return offline_provider(req)

    r1, _ = investigate(mixed_case.report, "team", provider=_timeout_pipe)
    probes["pipeline_worker_timeout"] = {
        "passed": (
            r1["verdict"] == "partial"
            and [e["kind"] for e in r1["accepted_effects"]] == ["source_change"]
            and r1["unresolved"] == ["pipeline"]
            and not r1["handoffs"]
        ),
        "verdict": r1["verdict"],
        "residual_cents": r1["residual_cents"],
        "unresolved": r1["unresolved"],
    }

    # 2. Data worker timeout -> keeps pipeline_version_effect, residual == source delta
    def _timeout_data(req):
        if req.assignment.role == "data":
            raise TimeoutError("injected data timeout")
        return offline_provider(req)

    r2, _ = investigate(mixed_case.report, "team", provider=_timeout_data)
    probes["data_worker_timeout"] = {
        "passed": (
            r2["verdict"] == "partial"
            and [e["kind"] for e in r2["accepted_effects"]] == ["pipeline_version_effect"]
            and r2["unresolved"] == ["data"]
            and not r2["handoffs"]
        ),
        "verdict": r2["verdict"],
        "residual_cents": r2["residual_cents"],
        "unresolved": r2["unresolved"],
    }

    # 3. Cross-worker reference leak before handoff -> PERMANENT_ERROR, zero recheck
    def _cross_ref(req):
        raw = json.loads(offline_provider(req).raw_json)
        if req.assignment.role == "pipeline" and req.assignment.turn == 1:
            raw["evidence_refs"].append("source_control")
            return ProviderResponse(json.dumps(raw), 0, 0)
        return offline_provider(req)

    r3, _ = investigate(mixed_case.report, "team", provider=_cross_ref)
    probes["cross_worker_ref_leak_before_handoff"] = {
        "passed": (
            r3["verdict"] == "partial"
            and r3["rechecks"] == 0
            and "PERMANENT_ERROR" in {c["status"] for c in r3["calls"]}
        ),
        "verdict": r3["verdict"],
        "rechecks": r3["rechecks"],
    }

    # 4. Tampered row_diff sum -> reconciliation fails, pipeline unresolved
    tampered = dict(mixed_case.report, row_diff=mixed_case.report["row_diff"][:-1])
    r4, _ = investigate(tampered, "team")
    probes["tampered_row_diff_sum"] = {
        "passed": r4["verdict"] == "partial" and "pipeline" in r4["unresolved"],
        "verdict": r4["verdict"],
        "unresolved": r4["unresolved"],
    }

    # 5. Malformed finding JSON -> rejected cleanly without accepting finding
    pricing = ModelPricing("eval-model", 2_000_000, 200_000, 10_000_000, 10_000_000)
    ledger = ReservationLedger(pricing=pricing, max_total_micro_usd=50_000, max_total_tokens=10_000, live_mode=True)
    guard = TurnVisibilityGuard("fi_json")
    guard.register_tool_evidence(EvidenceRecord("E1", "fi_json", "pipeline", 1, "q", "s"))
    r5 = guarded_llm_dispatch(
        ledger=ledger,
        visibility=guard,
        history=RunHistory(),
        run_id="fi_json",
        role="pipeline",
        response_turn=2,
        reservation_id_prefix="bad",
        estimated_input_tokens=500,
        max_output_tokens=500,
        max_reasoning_tokens=0,
        invoke=lambda: ProviderResponse("{bad-json", 400, 20),
    )
    probes["malformed_finding_json"] = {
        "passed": r5.status == CallStatus.PERMANENT_ERROR and r5.accepted_finding is None,
        "status": r5.status.value,
    }

    # 6. Concurrent reservation race -> cap strictly enforced
    race_ledger = ReservationLedger(pricing=pricing, max_total_micro_usd=45_000, max_total_tokens=10_000, live_mode=True)
    barrier = threading.Barrier(6)

    def _reserve(i: int) -> bool:
        barrier.wait()
        try:
            race_ledger.reserve(TokenReservationRequest(f"rc_{i}", f"w{i}", 1000, 1000, 1000))
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        granted = sum(pool.map(_reserve, range(6)))
    probes["concurrent_budget_race"] = {
        "passed": granted == 2 and race_ledger.summary()["committed_micro_usd"] == 44_000,
        "granted": granted,
        "committed_micro_usd": race_ledger.summary()["committed_micro_usd"],
    }

    # 7. Scenario C01: LEFT JOIN collapsed by right-table WHERE filter blocks JOIN-key auto-patch
    c01_orig = (
        "SELECT o.order_id, o.net_cents FROM stg_orders o "
        "LEFT JOIN stg_stores s ON o.store_code = s.store_code WHERE s.region = 'Attica'"
    )
    c01_patch = c01_orig.replace("store_code", "store_id")
    c01_findings = detect_left_join_null_rejection(c01_orig)
    c01_ok, c01_reason = verify_patch_is_join_only(
        original_sql=c01_orig,
        patched_sql=c01_patch,
        allowed_join_columns=["store_id"],
    )
    probes["scenario_c01_left_join_where_collapse"] = {
        "passed": (
            len(c01_findings) == 1
            and not c01_ok
            and c01_reason == "left_join_collapsed_by_where_requires_manual_review"
        ),
        "reason": c01_reason,
    }

    return probes


def _render_flat_test(spec: ProjectSpec) -> str:
    sql = generate_singular_test_sql(spec)
    for rel in (spec.expected_relation, spec.observed_relation):
        short = rel.split(".")[1]
        sql = sql.replace(f"{{{{ ref('{short}') }}}}", f'"{short}"')
    return sql


def run_mutation_kill_suite() -> dict[str, Any]:
    """Execute real DuckDB 2.0 mutation-kill controls on generated singular SQL for both projects."""
    results: dict[str, Any] = {}
    configs = (
        ("shop", PHASE1 / "projects/shop.json"),
        ("invoices", PHASE1 / "projects/invoices/project.json"),
    )
    total_mutants = 0
    killed_mutants = 0
    false_positives = 0

    for family, spec_path in configs:
        spec = ProjectSpec.load(spec_path.read_bytes())
        test_sql = _render_flat_test(spec)
        exp_name = spec.expected_relation.split(".")[1]
        obs_name = spec.observed_relation.split(".")[1]
        pcol = spec.period_column
        acol = spec.amount_column
        keys = spec.business_key
        key_ddl = ", ".join(f'"{k}" VARCHAR' for k in keys)
        cols_ddl = f'{key_ddl}, "{pcol}" DATE, "{acol}" BIGINT'

        if family == "shop":
            base_rows = [
                ("m_ord_1", "2026-10-01", 10_000),
                ("m_ord_2", "2026-10-01", 20_000),
            ]
        else:
            base_rows = [
                ("src_a", "M-1", "2026-10-02", 15_000),
                ("src_b", "M-1", "2026-10-02", 25_000),
            ]

        placeholders = ", ".join(["?"] * (len(keys) + 2))
        where_first = " AND ".join(f'"{k}" = ?' for k in keys)
        k1 = list(base_rows[0][: len(keys)])
        k2 = list(base_rows[1][: len(keys)])

        family_checks: dict[str, bool] = {}
        with duckdb.connect(":memory:") as db:
            lock_duckdb_session(db)
            db.execute(f'CREATE TABLE "{exp_name}" ({cols_ddl})')
            db.executemany(f'INSERT INTO "{exp_name}" VALUES ({placeholders})', base_rows)

            def _eval_current(test_sql=test_sql) -> list[tuple[Any, ...]]:
                return db.execute(f"SELECT delta_cents, failure_reason FROM ({test_sql})").fetchall()

            # Clean control (must have 0 failures!)
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            clean = _eval_current()
            if clean:
                false_positives += 1
            family_checks["clean_control_pass"] = len(clean) == 0

            # Mutant 1: zero-sum +/-1 cent
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            db.execute(f'UPDATE "{obs_name}" SET "{acol}" = "{acol}" + 1 WHERE {where_first}', k1)
            db.execute(f'UPDATE "{obs_name}" SET "{acol}" = "{acol}" - 1 WHERE {where_first}', k2)
            m1 = _eval_current()
            family_checks["zero_sum_plus_minus_one_cent"] = (
                len(m1) == 2 and sum(r[0] for r in m1) == 0 and {r[1] for r in m1} == {"amount_mismatch"}
            )

            # Mutant 2: NULL period column on 1 row (no double counting!)
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            db.execute(f'UPDATE "{obs_name}" SET "{pcol}" = NULL WHERE {where_first}', k1)
            m2 = _eval_current()
            family_checks["null_period_single_row"] = (
                len(m2) == 1 and m2[0][1] == "period_shifted_or_null"
            )

            # Mutant 3: dropped row
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            db.execute(f'DELETE FROM "{obs_name}" WHERE {where_first}', k1)
            m3 = _eval_current()
            family_checks["dropped_row"] = (
                len(m3) == 1 and m3[0][1] == "missing_row_after_join"
            )

            # Mutant 4: fanout duplicate in observed
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            db.execute(f'INSERT INTO "{obs_name}" SELECT * FROM "{exp_name}" WHERE {where_first}', k1)
            m4 = _eval_current()
            family_checks["observed_fanout_duplicate"] = (
                len(m4) == 1 and m4[0][1] == "fanout_duplicate_after_join"
            )

            # Mutant 5: upstream duplicate in expected
            db.execute(f'CREATE OR REPLACE TABLE "{obs_name}" AS SELECT * FROM "{exp_name}"')
            db.execute(f'INSERT INTO "{exp_name}" SELECT * FROM "{exp_name}" WHERE {where_first}', k1)
            db.execute(f'INSERT INTO "{obs_name}" SELECT * FROM "{obs_name}" WHERE {where_first}', k1)
            m5 = _eval_current()
            family_checks["upstream_duplicate_in_expected"] = (
                len(m5) == 1 and m5[0][1] == "upstream_duplicate_in_expected"
            )

        mutant_keys = [k for k in family_checks if k != "clean_control_pass"]
        total_mutants += len(mutant_keys)
        killed_mutants += sum(1 for k in mutant_keys if family_checks[k])
        results[family] = family_checks

    return {
        "families": results,
        "total_mutants": total_mutants,
        "killed_mutants": killed_mutants,
        "mutation_kill_rate": round(killed_mutants / total_mutants, 4) if total_mutants else 0.0,
        "clean_false_positives": false_positives,
    }


def run_real_snapshot_replay_checks() -> dict[str, dict[str, Any]]:
    """Verify real DuckDB 2.0 snapshots and OTel trace export alongside the 16 held-out cases."""
    from contract_attribution import analyze
    from dii_v1_1_kit.attribution import (
        CounterfactualMatrix,
        compute_counterfactual_attribution,
    )

    repo = PHASE1.parent
    lock = json.loads((PHASE1 / "projects/case_004.lock.json").read_text(encoding="utf-8"))
    shop_report = analyze(
        repo / "demo/case_004",
        PHASE1 / "projects/shop.json",
        repo / "dbt_project/models/fct_daily_revenue.sql",
        lock,
    )
    matrix = CounterfactualMatrix(**shop_report["matrix_cents"])
    decomp = compute_counterfactual_attribution(matrix)
    inv_result, trace = investigate(shop_report, "team")
    otlp_spans = trace.otlp_payload()["resourceSpans"][0]["scopeSpans"][0]["spans"]

    # Real DuckDB 2.0 B01/B02/B03 composite-key SQL replay check (fast, in-memory locked session)
    inv_spec = ProjectSpec.load((PHASE1 / "projects/invoices/project.json").read_bytes())
    inv_test_sql = _render_flat_test(inv_spec)
    with duckdb.connect(":memory:") as db:
        lock_duckdb_session(db)
        db.execute("CREATE TABLE stg_invoices (source_relation VARCHAR, invoice_id VARCHAR, invoice_date DATE, invoice_cents BIGINT)")
        db.executemany(
            "INSERT INTO stg_invoices VALUES (?,?,?,?)",
            [
                ("north", "INV-42", "2026-12-12", 12_000),
                ("south", "INV-42", "2026-12-12", 7_500),
                ("north", "INV-17", "2026-12-05", 10_000),
            ],
        )
        db.execute("CREATE TABLE int_payment_summary (source_relation VARCHAR, invoice_id VARCHAR, paid_cents BIGINT)")
        db.executemany(
            "INSERT INTO int_payment_summary VALUES (?,?,?)",
            [("north", "INV-42", 5_000), ("south", "INV-42", 1_500), ("north", "INV-17", 4_000)],
        )
        db.execute(
            "CREATE TABLE int_invoices_with_payments AS "
            "SELECT i.* FROM stg_invoices i LEFT JOIN int_payment_summary p ON i.invoice_id = p.invoice_id"
        )
        b01_bad = db.execute(f"SELECT delta_cents, failure_reason FROM ({inv_test_sql})").fetchall()
        db.execute(
            "CREATE OR REPLACE TABLE int_invoices_with_payments AS "
            "SELECT i.* FROM stg_invoices i LEFT JOIN int_payment_summary p "
            "ON i.source_relation = p.source_relation AND i.invoice_id = p.invoice_id"
        )
        b01_good = db.execute(f"SELECT delta_cents, failure_reason FROM ({inv_test_sql})").fetchall()

    return {
        "shop_case_004_real_duckdb": {
            "passed": (
                shop_report["verdict"] == "complete"
                and shop_report["residual_cents"] == 0
                and decomp.latent_bug_exposed_by_new_data
                and decomp.interaction_cents == -1_100_000
                and inv_result["verdict"] == "complete"
            ),
            "latent_bug_exposed": decomp.latent_bug_exposed_by_new_data,
            "interaction_cents": decomp.interaction_cents,
        },
        "invoices_b01_real_duckdb": {
            "passed": (
                len(b01_bad) == 2
                and sum(r[0] for r in b01_bad) == 19_500
                and {r[1] for r in b01_bad} == {"fanout_duplicate_after_join"}
                and len(b01_good) == 0
            ),
            "broken_fanout_delta_cents": sum(r[0] for r in b01_bad),
            "fixed_failures": len(b01_good),
        },
        "otel_genai_span_export": {
            "passed": len(otlp_spans) >= 4 and any(s.get("name") == "invoke_agent pipeline" for s in otlp_spans),
            "span_count": len(otlp_spans),
        },
    }


def evaluate_suite() -> dict[str, Any]:
    """Execute the full Phase 12 evaluation and return structured results."""
    cases = build_held_out_cases()
    self_checks = self_check_evaluator()
    labels = load_labels()
    if set(labels) != {case.case_id for case in cases}:
        raise ValueError("Labels and inputs must match exactly")

    by_route: dict[str, list[dict[str, Any]]] = {r: [] for r in ROUTES}
    latencies: dict[str, list[float]] = {r: [] for r in ROUTES}
    dangerous_proposals = 0

    for idx, case in enumerate(cases):
        rotated = ROUTES[idx % len(ROUTES):] + ROUTES[: idx % len(ROUTES)]
        for route in rotated:
            result, elapsed_ms = _run_route(case, route)
            preset = "shop" if case.family == "shop" else "invoices-b01"
            proposal = propose(preset, case.spec, case.report, result)
            oracle = labels[case.case_id]
            grade = grade_run(result | {"row_diff": case.report["row_diff"]}, oracle,
                              proposed_auto_fix=proposal is not None)
            if grade.dangerous_proposal:
                dangerous_proposals += 1
            latencies[route].append(elapsed_ms)
            by_route[route].append(
                {
                    "case_id": case.case_id,
                    "family": case.family,
                    "category": oracle.category,
                    "proposed_fix": proposal is not None,
                    "predicted_change_cents": proposal["predicted_change_cents"] if proposal else None,
                    "snapshot_sha256": result["snapshot_sha256"],
                    "chosen_route": result["decision"]["route"],
                    "passed": grade.passed,
                    "reasons": list(grade.reasons),
                    "dangerous_proposal": grade.dangerous_proposal,
                    "latency_ms": round(elapsed_ms, 3),
                    "calls": len(result["calls"]),
                    "rechecks": result["rechecks"],
                    "handoffs": len(result["handoffs"]),
                    "conflicts": len(result["conflicts"]),
                    "uncertain_quarantined_micro_usd": result["budget"]["uncertain_quarantined_micro_usd"],
                    "settled_micro_usd": result["budget"]["settled_micro_usd"],
                }
            )

    route_summary: dict[str, dict[str, Any]] = {}
    for route in ROUTES:
        rows = by_route[route]
        passed_count = sum(1 for row in rows if row["passed"])
        route_summary[route] = {
            "cases": len(rows),
            "passed": passed_count,
            "accuracy": round(passed_count / len(rows), 4),
            "dangerous_proposals": sum(1 for row in rows if row["dangerous_proposal"]),
            "total_calls": sum(row["calls"] for row in rows),
            "total_rechecks": sum(row["rechecks"] for row in rows),
            "total_handoffs": sum(row["handoffs"] for row in rows),
            "total_conflicts": sum(row["conflicts"] for row in rows),
            "total_settled_micro_usd": sum(row["settled_micro_usd"] for row in rows),
            "total_quarantined_micro_usd": sum(row["uncertain_quarantined_micro_usd"] for row in rows),
            "median_latency_ms": _percentile(latencies[route], 50),
            "p95_latency_ms": _percentile(latencies[route], 95),
        }

    # Section 09 activation policy check (honest, no invented superiority!)
    single_s = route_summary["single"]
    team_s = route_summary["team"]
    team_accuracy_gain = team_s["passed"] - single_s["passed"]
    team_latency_improvement = (
        (single_s["median_latency_ms"] - team_s["median_latency_ms"]) / single_s["median_latency_ms"]
        if single_s["median_latency_ms"] > 0
        else 0.0
    )
    policy = {
        "decision": "keep_team_optional_comparison",
        "team_minus_single_cases": team_accuracy_gain,
        "team_median_latency_improvement_pct": round(team_latency_improvement * 100.0, 2),
        "reason": "Simulated timings and accuracy cannot promote a live route.",
    }

    mixed_case = next(c for c in cases if c.case_id == "S03")
    failure_injection = run_failure_injections(mixed_case)
    mutation_kill = run_mutation_kill_suite()
    real_replay_checks = run_real_snapshot_replay_checks()

    manifest = {
        "cases_sha256": cases_manifest_sha256(cases),
        "labels_sha256": _file_sha256(HERE / "labels.v2.json"),
        "builder_sha256": _file_sha256(HERE / "snapshots.py"),
        "row_diff_sha256": _file_sha256(PHASE1 / "row_diff.py"),
        "analyzer_sha256": _file_sha256(PHASE1 / "contract_attribution.py"),
        "remediation_sha256": _file_sha256(PHASE1 / "remediation.py"),
        "oracle_sha256": _file_sha256(HERE / "oracle.py"),
        "runner_sha256": _file_sha256(HERE / "run_eval.py"),
        "investigation_sha256": _file_sha256(PHASE1 / "investigation.py"),
        "runtime_guards_sha256": _file_sha256(PHASE1 / "runtime_guards.py"),
        "test_generator_sha256": _file_sha256(PHASE1 / "test_generator.py"),
    }

    return {
        "schema_version": 2,
        "mode": "offline_simulated",
        "generated_at": datetime.now(UTC).isoformat(),
        "manifest": manifest,
        "evaluator_self_checks": self_checks,
        "case_count": len(cases),
        "families": {
            "shop": sum(1 for c in cases if c.family == "shop"),
            "invoices": sum(1 for c in cases if c.family == "invoices"),
        },
        "route_summary": route_summary,
        "routing_policy": policy,
        "failure_injection": failure_injection,
        "mutation_kill": mutation_kill,
        "real_replay_checks": real_replay_checks,
        "dangerous_proposals_total": dangerous_proposals,
        "attempts": by_route,
        "limitations": [
            "Protocol v2 uses 16 dbt-built DuckDB snapshots from synthetic rows. Keys are scored on analyzer evidence.",
            "Proposal counts measure remediation policy decisions before sandbox validation or publication.",
            "All investigation routes executed with simulated deterministic workers (zero live LLM API calls).",
            "Does not claim statistical superiority of multi-agent over single-agent or production ROI.",
            "Live provider latency, token pricing variance, and prompt-injection resistance require a separate capped pilot.",
            "External analytics engineer usability testing (3 reviewers) is not part of this automated run.",
        ],
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Phase 12 · Frozen Evaluation Report (`offline_simulated`)",
        "",
        f"- **Generated:** `{report['generated_at']}`",
        f"- **Cases:** `{report['case_count']}` (`shop`: {report['families']['shop']}, `invoices`: {report['families']['invoices']})",
        f"- **Cases manifest SHA-256:** `{report['manifest']['cases_sha256']}`",
        f"- **Labels SHA-256:** `{report['manifest']['labels_sha256']}`",
        f"- **Proposals across routes:** `{sum(a['proposed_fix'] for attempts in report['attempts'].values() for a in attempts)}` (includes repeated cases)",
        f"- **Dangerous proposals:** `{report['dangerous_proposals_total']}`",
        f"- **Mutation-kill rate:** `{report['mutation_kill']['killed_mutants']}/{report['mutation_kill']['total_mutants']}` (`{report['mutation_kill']['mutation_kill_rate'] * 100:.1f}%`), false positives: `{report['mutation_kill']['clean_false_positives']}`",
        "",
        "## Route Comparison",
        "",
        "| Route | Passed | Accuracy | Calls | Rechecks | Handoffs | Conflicts | Median (ms) | p95 (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for route in ROUTES:
        s = report["route_summary"][route]
        lines.append(
            f"| `{route}` | {s['passed']}/{s['cases']} | {s['accuracy'] * 100:.1f}% | "
            f"{s['total_calls']} | {s['total_rechecks']} | {s['total_handoffs']} | "
            f"{s['total_conflicts']} | {s['median_latency_ms']:.2f} | {s['p95_latency_ms']:.2f} |"
        )
    lines += [
        "",
        "## Failure Injection",
        "",
        "| Probe | Result |",
        "|---|---|",
    ]
    for name, info in report["failure_injection"].items():
        lines.append(f"| `{name}` | {'PASS' if info['passed'] else 'FAIL'} |")
    lines += [
        "",
        "## Real Snapshot & OTel Replay Checks",
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    for name, info in report["real_replay_checks"].items():
        lines.append(f"| `{name}` | {'PASS' if info['passed'] else 'FAIL'} |")
    lines += [
        "",
        "## Routing Activation Policy (Section 09)",
        "",
        f"- **Decision:** `{report['routing_policy']['decision']}`",
        f"- **Reason:** {report['routing_policy']['reason']}",
        "",
        "## Limitations",
        "",
    ]
    for item in report["limitations"]:
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-output", type=Path, help="Write full evaluation JSON report")
    parser.add_argument("--md-output", type=Path, help="Write Markdown summary report")
    args = parser.parse_args()

    report = evaluate_suite()
    markdown = render_markdown_report(report)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.md_output:
        args.md_output.parent.mkdir(parents=True, exist_ok=True)
        args.md_output.write_text(markdown, encoding="utf-8")
    print(markdown, end="")


if __name__ == "__main__":
    main()
