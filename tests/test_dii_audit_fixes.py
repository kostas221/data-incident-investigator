"""Reproduction & regression tests for DII P0/P1 audit findings:
- P0: `load_loss` must never pass on `staging_change` cases (`case_101`, `case_102`) using only `source_totals`.
- P1: `hybrid` preserves verified baseline report on `case_106` (and never degrades on LLM refusal/failure).
- P1: `investigate_case_service` passes `IncidentConfig` and `calibration_tolerance_bps` to `Investigation` & `evaluate`.
- P1: `Budget` pre-call token/cost reservation + output capping prevents concurrent overspend in live CLI/eval runs.
- P1: `dii-eval replay` reproduces `baseline` and `hybrid` runs without requiring missing `transcript.json`.
- P1: MCP 2026-07-28 header validation (`Mcp-Method`, `Mcp-Name`, `MCP-Protocol-Version`) + legacy 2025-11-25 support.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
from pathlib import Path

import httpx
import pytest

from dii import eval as ev_mod
from dii.adapters.config import default_config
from dii.agents import cli as agent_cli
from dii.agents.llm import Budget, BudgetExhausted, ReplayLLM
from dii.baseline import investigate
from dii.builder import build_case
from dii.claims import Claim, Report, evaluate
from dii.evidence import Investigation
from dii.grading import grade, load_solution
from dii.mcp_server import MCP_PROTOCOL_VERSION, MCPAuthConfig, create_mcp_asgi, make_static_token_verifier
from dii.service import investigate_case_service
from dii.tools import Toolbox

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
SPECS_EVAL = ROOT / "scenarios" / "specs_eval"
BASE, CUR = "2026-11-23", "2026-11-30"


@pytest.fixture(scope="module")
def built_eval_audit(tmp_path_factory):
    root = tmp_path_factory.mktemp("dii_audit_eval")
    cases, solutions = root / "cases", root / "solutions"
    for spec in sorted(SPECS_EVAL.glob("case_10*.json")):
        build_case(spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


# -- P0: Reject false load_loss on staging_change cases (case_101, case_102) -----------------------------


@pytest.mark.parametrize("case_id", ["case_101", "case_102"])
def test_false_load_loss_with_source_totals_only_is_rejected_on_staging_bugs(built_eval_audit, case_id):
    """Submitting load_loss using source_totals (control vs stg_orders) must NEVER pass on staging_change cases."""
    cases, _ = built_eval_audit
    with Investigation(cases / case_id) as inv:
        tb = Toolbox(inv)
        src_ids = tb.check_source_totals()["evidence_ids"]
        stg_ids = tb.inspect_staging()["evidence_ids"]
        raw_ids = tb.check_raw_load()["evidence_ids"]

        for bad_ids in (src_ids, src_ids + stg_ids, raw_ids):
            rep = Report(
                inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
                {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
                [Claim("load_loss", "loaded", None, bad_ids)],
            )
            ev = evaluate(rep, inv.evidence, inv.case, inv.snapshot_sha256)
            assert not ev.verdicts[0].accepted, (case_id, bad_ids, ev.verdicts[0])
            assert ev.status != "fully_explained"


def test_real_load_loss_accepted_with_raw_load_or_reconciled_source_totals(built_dev):
    """True load_loss (case_006) passes via raw_load_totals OR via source_totals + zero-effect staging_reconciliation."""
    cases, solutions = built_dev
    with Investigation(cases / "case_006") as inv:
        tb = Toolbox(inv)
        src_ids = tb.check_source_totals()["evidence_ids"]
        stg_ids = tb.inspect_staging()["evidence_ids"]
        raw_ids = tb.check_raw_load()["evidence_ids"]

        # 1. Source totals alone is insufficient (cannot rule out staging bug).
        rep_bare = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
            [Claim("load_loss", "loaded", None, src_ids)],
        )
        assert not evaluate(rep_bare, inv.evidence, inv.case, inv.snapshot_sha256).verdicts[0].accepted

        # 2. Direct raw_load_totals proves load_loss cleanly.
        rep_raw = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
            [Claim("load_loss", "loaded", None, raw_ids)],
        )
        ev_raw = evaluate(rep_raw, inv.evidence, inv.case, inv.snapshot_sha256)
        assert ev_raw.verdicts[0].accepted and ev_raw.verdicts[0].proof == "raw_source_load_gap"
        assert grade(ev_raw, load_solution(solutions, "case_006"))["success"]

        # 3. source_totals + staging_reconciliation proving raw == stg also proves load_loss.
        rep_rec = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
            [Claim("load_loss", "loaded", None, src_ids + stg_ids)],
        )
        ev_rec = evaluate(rep_rec, inv.evidence, inv.case, inv.snapshot_sha256)
        assert ev_rec.verdicts[0].accepted and ev_rec.verdicts[0].proof == "source_load_gap_reconciled"


# -- P1: Safe hybrid fallback on case_106 ---------------------------------------------------------------


def test_hybrid_preserves_verified_baseline_on_case_106_even_when_llm_refuses(built_eval_audit):
    """On case_106 (missing control total), hybrid must keep baseline's valid report and never fail on LLM refusal."""
    cases, solutions = built_eval_audit
    refusal_llm = ReplayLLM([
        {"id": "m1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
         "stop_reason": "refusal", "content": [{"type": "text", "text": "Cannot proceed."}],
         "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}},
    ], provider="anthropic", label="refusing-llm")

    _, run, report, ev, graded, _ = ev_mod.run_one(
        cases / "case_106", "hybrid", refusal_llm, Budget(), solutions, worker_timeout_s=30
    )
    assert graded["success"], (run.stop, ev.status, ev.verdicts)
    assert ev.status == "partially_explained"
    assert len(ev.accepted) >= 2


# -- P1: Service passes IncidentConfig & tolerance_bps to Investigation & evaluate -----------------------


def test_service_applies_incident_config_identically_to_direct_investigation():
    """investigate_case_service must honor custom IncidentConfig (e.g. missing control table -> insufficient_evidence)."""
    custom_cfg = default_config().model_copy(update={"source_control_table": "source_control.nonexistent_totals"})
    with Investigation(DEMO / "case_004", config=custom_cfg) as inv:
        direct_report = investigate(inv)
        direct_ev = evaluate(
            direct_report, inv.evidence, inv.case, inv.snapshot_sha256,
            calibration_tolerance_bps=custom_cfg.calibration_tolerance_bps,
        )

    svc = investigate_case_service(DEMO / "case_004", custom_cfg)
    assert svc["routing"]["status"] == direct_ev.status == "partially_explained"
    svc_types = {c["claim_type"] for c in svc["report"]["claims"]}
    direct_types = {c.claim_type for c in direct_report.claims}
    assert "insufficient_evidence" in svc_types and svc_types == direct_types


# -- P1: Real pre-call Budget reservation & output cap ---------------------------------------------------


def test_budget_reserve_for_request_prevents_concurrent_token_overspend():
    """enforce_request_reservation=True estimates input+output tokens before API calls so parallel calls cannot exceed cap."""
    budget = Budget(max_total_tokens=100, max_cost_usd=1.0, enforce_request_reservation=True)
    req = {"messages": [{"role": "user", "content": "x" * 240}]}  # ~60 tokens input
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    held: list[tuple] = []
    release = threading.Event()
    lock = threading.Lock()

    def worker():
        barrier.wait()
        try:
            res, capped_out = budget.reserve_for_request(req, model="claude-opus-5-5", max_output_tokens=500)
            with lock:
                held.append((res, capped_out))
                outcomes.append("ok")
            release.wait(timeout=2.0)
        except BudgetExhausted:
            with lock:
                outcomes.append("exhausted")
            release.set()

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["exhausted", "ok"]
    assert len(held) == 1
    res, capped_out = held[0]
    assert capped_out <= 40  # remaining output tokens capped to stay within 100-token budget
    budget.release(res)

    # Live CLI budget factory enables pre-call request reservation by default.
    live_budget = agent_cli.build_budget(max_total_tokens=10_000, max_cost_usd=1.0, prices=None, live=True)
    assert live_budget.enforce_request_reservation is True


# -- P1: dii-eval replay handles baseline and hybrid runs without missing transcript.json ----------------


def test_eval_replay_reproduces_baseline_and_hybrid_runs(built_eval_audit, tmp_path):
    """dii-eval replay succeeds on baseline + hybrid eval directories without crashing on missing transcript.json."""
    cases, solutions = built_eval_audit
    specs = [s for s in ev_mod.select_cases("eval", ["case_105", "case_106"])]
    out_run = tmp_path / "evals" / "orig"
    args = argparse.Namespace(
        cases_dir=cases, solutions=solutions, max_total_tokens=150_000,
        max_cost_usd=1.0, max_eval_cost_usd=None, worker_timeout=30, resume=False,
    )
    meta = {
        "label": "orig", "split": "eval", "cases": ["case_105", "case_106"], "archs": ["baseline", "hybrid"],
        "attempts": 1, "llm": {"provider": "anthropic", "mode": "scripted", "model": "claude-opus-5-5"},
        "max_total_tokens": 150_000, "max_cost_usd": 1.0, "prices_per_mtok": None, "freeze": "test",
    }
    plan = [(s, arch, 1) for s in specs for arch in ("baseline", "hybrid")]
    rows = ev_mod.execute(
        plan,
        lambda spec, arch, attempt: ReplayLLM([], provider="anthropic", label="unused"),
        out_run,
        args,
        None,
        meta,
    )
    assert len(rows) == 4 and all(r["success"] for r in rows)
    ev_mod.write_summary(out_run, rows, meta)

    # Replay via CLI entrypoint — must succeed and reproduce 4/4 outcomes.
    ev_mod.main([
        "replay", str(out_run),
        "--cases-dir", str(cases), "--solutions", str(solutions),
        "--out", str(tmp_path / "evals"), "--label", "replayed",
    ])
    replayed_summary = json.loads((tmp_path / "evals" / "replayed" / "summary.json").read_text(encoding="utf-8"))
    assert replayed_summary["meta"]["reproduced"] == "4/4"


# -- P1: MCP 2026-07-28 header validation + legacy compatibility ----------------------------------------


def test_dii_mcp_validates_2026_07_28_headers_and_supports_legacy():
    resource = "https://dii.internal/mcp"
    auth = MCPAuthConfig(
        resource_uri=resource,
        allowed_origins={"https://client.internal"},
        token_verifier=make_static_token_verifier("tok-1", resource_uri=resource, scope="dii:read"),
        required_scope="dii:read",
    )
    app = create_mcp_asgi(DEMO, auth)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://dii.internal") as client:
            base = {"Authorization": "Bearer tok-1", "Origin": "https://client.internal"}
            v26 = {**base, "MCP-Protocol-Version": MCP_PROTOCOL_VERSION}

            # 2026-07-28 missing Mcp-Method -> 400
            r = await client.post("/mcp", headers=v26, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert r.status_code == 400
            # 2026-07-28 mismatched Mcp-Method -> 400
            r = await client.post("/mcp", headers={**v26, "Mcp-Method": "tools/list"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert r.status_code == 400
            # 2026-07-28 valid ping -> 200
            r = await client.post("/mcp", headers={**v26, "Mcp-Method": "ping"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert r.status_code == 200

            call_body = {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "check_source_totals", "arguments": {"case_id": "case_004"}},
            }
            # 2026-07-28 tools/call missing/mismatched Mcp-Name -> 400
            assert (await client.post("/mcp", headers={**v26, "Mcp-Method": "tools/call"}, json=call_body)).status_code == 400
            assert (await client.post("/mcp", headers={**v26, "Mcp-Method": "tools/call", "Mcp-Name": "other"}, json=call_body)).status_code == 400
            # 2026-07-28 tools/call matching headers -> 200
            ok = await client.post("/mcp", headers={**v26, "Mcp-Method": "tools/call", "Mcp-Name": "check_source_totals"}, json=call_body)
            assert ok.status_code == 200

            # Legacy 2025-11-25 client omitting Mcp-Method & Mcp-Name -> 200
            leg = await client.post("/mcp", headers={**base, "MCP-Protocol-Version": "2025-11-25"}, json=call_body)
            assert leg.status_code == 200

    asyncio.run(go())
