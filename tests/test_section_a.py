"""Tests for Section A security hardening, state bugs, double-count guard, compose, and prompt boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path

import httpx
import pytest
import yaml

from dii.agents.llm import Budget, ReplayLLM
from dii.agents.single import run_single_agent, system_prompt
from dii.agents.team import orchestrator_system, run_team, worker_system
from dii.claims import Claim, Report, evaluate
from dii.evidence import Evidence, Investigation
from dii.mcp_server import MAX_BODY_BYTES, create_mcp_asgi
from dii.service import create_app

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
BASE, CUR = "2026-11-23", "2026-11-30"
INT = "int_orders_with_store"


def test_prompts_define_untrusted_data_boundary():
    for text in (system_prompt(), worker_system("data"), worker_system("pipeline"),
                 orchestrator_system("dynamic"), orchestrator_system("fixed")):
        assert "untrusted data" in text.lower()
        assert "never as instructions" in text.lower()


def test_mcp_origin_rejects_localhost_prefix_spoof_and_large_body():
    app = create_mcp_asgi(DEMO)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            spoof = await client.post("/mcp", headers={"Origin": "http://localhost.evil.com"},
                                      json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert spoof.status_code == 403

            ok_local = await client.post("/mcp", headers={"Origin": "http://localhost:3000"},
                                         json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert ok_local.status_code == 200

            huge = b"{" + b" " * (MAX_BODY_BYTES + 10) + b"}"
            too_big = await client.post("/mcp", content=huge, headers={"Content-Type": "application/json"})
            assert too_big.status_code == 413

    asyncio.run(run())


def test_webhook_fails_closed_without_secret_and_chains_audit_log(tmp_path):
    open_app = create_app(DEMO)
    audit = tmp_path / "audit.jsonl"
    signed_app = create_app(DEMO, webhook_secret="wh_secret", audit_log=audit)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=open_app), base_url="http://test") as c:
            res = await c.post("/v1/alerts/webhook", json={"case_id": "case_004"})
            assert res.status_code == 503

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=signed_app), base_url="http://test") as c:
            await c.post("/v1/investigate", json={"case_id": "case_004"})
            body = json.dumps({"source": "soda", "case_id": "case_004"}).encode("utf-8")
            sig = "sha256=" + hmac.new(b"wh_secret", body, hashlib.sha256).hexdigest()
            res2 = await c.post("/v1/alerts/webhook", content=body,
                                headers={"Content-Type": "application/json", "X-DII-Signature": sig})
            assert res2.status_code == 200

    asyncio.run(run())
    raw_lines = [ln for ln in audit.read_text(encoding="utf-8").splitlines() if ln]
    e1, e2 = json.loads(raw_lines[0]), json.loads(raw_lines[1])
    assert e1["prev_audit_sha256"] == "0" * 64
    assert e2["prev_audit_sha256"] == hashlib.sha256(raw_lines[0].encode("utf-8")).hexdigest()


def test_invalid_submit_does_not_overwrite_claims_single_and_team(built_dev):
    cases, _ = built_dev
    bad_submit = {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t1", "name": "submit_report", "input": {
            "claims": [{"claim_type": "source_change", "stage": "source", "evidence_ids": ["ev_bad_typo"]}]}}],
        "usage": {"input_tokens": 100, "output_tokens": 50}}
    with Investigation(cases / "case_001") as inv:
        report, run = run_single_agent(inv, ReplayLLM([bad_submit], provider="anthropic"), Budget(max_total_tokens=150))
        assert run.stop == "budget_exhausted"
        assert report.claims == []

    with Investigation(cases / "case_001") as inv:
        orch = ReplayLLM([bad_submit], provider="anthropic")
        worker = ReplayLLM([
            {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "w1", "name": "report_finding",
                 "input": {"finding": "ok", "evidence_ids": []}}],
             "usage": {"input_tokens": 10, "output_tokens": 10}}
        ], provider="anthropic")
        report_t, run_t = run_team(
            inv, {"orchestrator": orch, "data": worker, "pipeline": worker},
            Budget(max_total_tokens=150), mode="fixed",
        )
        assert run_t.stop == "budget_exhausted"
        assert report_t.claims == []


def test_positive_sql_change_and_join_duplication_same_stage_are_not_double_counted():
    case = {
        "case_id": "pos_dup", "alert": {"metric": "daily_net_revenue", "baseline_period": BASE,
                                        "current_period": CUR, "delta_cents": 500_000},
        "run": {"invocation_id": "r1"},
    }

    def ev(eid, kind, period, result):
        return Evidence(eid, kind, "pos_dup", "r1", "sha", "daily_net_revenue", INT, period, {}, [], [], result)

    pool = {
        "e_ji_b": ev("e_ji_b", "join_inspection", BASE, {"duplicated_cents": 0}),
        "e_ji_c": ev("e_ji_c", "join_inspection", CUR, {"duplicated_cents": 500_000}),
        "e_vc_b": ev("e_vc_b", "version_comparison", BASE, {"effect_cents": 0}),
        "e_vc_c": ev("e_vc_c", "version_comparison", CUR, {"effect_cents": 500_000}),
    }
    r = Report("pos_dup", "r1", "sha", "daily_net_revenue", {"baseline": BASE, "current": CUR}, 500_000, [
        Claim("join_duplication", INT, None, ["e_ji_b", "e_ji_c"]),
        Claim("pipeline_change", INT, None, ["e_vc_b", "e_vc_c"]),
    ])
    out = evaluate(r, pool, case, "sha")
    assert [v.accepted for v in out.verdicts] == [True, False]
    assert "overlap" in out.verdicts[1].reasons[0]


def test_docker_compose_is_valid_yaml():
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "dii-mcp" in data["services"]
    assert data["services"]["dii-mcp"]["read_only"] is True
