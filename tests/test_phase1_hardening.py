"""Regression tests for Phase 1 production hardening fixes."""

from __future__ import annotations

import asyncio
import json

import duckdb
import pytest

from dii.agents import cli
from dii.agents.llm import Budget, OpenAIResponsesFormat, ReplayLLM, Usage, _call_with_retry
from dii.agents.single import _describe_error, run_single_agent
from dii.agents.team import arun_team, run_team
from dii.checks import summarize
from dii.claims import Claim, Report, evaluate, render
from dii.evidence import Investigation, safe_resolve, sql_diff
from dii.snapshot import open_readonly

BASE, CUR = "2026-11-23", "2026-11-30"
INT = "int_orders_with_store"


def test_summarize_join_inspection_includes_duplication_fields(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_007") as inv:
        ev = inv.join_inspection(INT, CUR)
    line = summarize(ev)
    assert "duplicated=+" not in line
    assert "duplicated=" in line
    assert "5.000,00" in line


def test_duckdb_open_readonly_blocks_external_file_access(built_dev, tmp_path):
    cases, _ = built_dev
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    with open_readonly(cases / "case_001" / "snapshot.duckdb") as con:
        with pytest.raises(duckdb.PermissionException):
            con.execute("select * from read_csv_auto(?)", [str(secret)]).fetchall()
        with pytest.raises(duckdb.InvalidInputException):
            con.execute("set enable_external_access = true")


def test_safe_resolve_blocks_path_traversal(tmp_path):
    base = tmp_path / "case"
    base.mkdir()
    assert safe_resolve(base, "sql/before/m.sql") == (base / "sql/before/m.sql").resolve()
    with pytest.raises(ValueError, match="escapes"):
        safe_resolve(base, "../secret.txt")


def test_sql_diff_does_not_mark_where_and_change_as_join_only():
    before = """
    select o.order_id, o.net_cents
    from main.stg_orders o
    inner join main.stg_stores s
        on o.store_id = s.store_id
    where o.status = 'completed'
        and o.net_cents > 0
    """
    after = """
    select o.order_id, o.net_cents
    from main.stg_orders o
    inner join main.stg_stores s
        on o.store_id = s.store_id
    where o.status = 'completed'
        and o.net_cents > 100
    """
    assert sql_diff(before, after)["join_only"] is False


def test_sql_diff_detects_real_join_change_even_with_block_comments():
    before = """
    /* model header */
    select o.order_id from main.stg_orders o
    inner join main.stg_stores s on o.store_id = s.store_id
    """
    after = """
    /* updated header */
    select o.order_id from main.stg_orders o
    inner join main.stg_stores s on o.store_code = s.store_code
    """
    assert sql_diff(before, after)["join_only"] is True


def test_evaluate_does_not_mutate_input_claims(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_001") as inv:
        st = [inv.source_totals(p).evidence_id for p in (BASE, CUR)]
        claim = Claim("load_loss", "loaded", None, st)
        report = Report(
            inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
            {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"], [claim],
        )
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
    assert not ev.verdicts[0].accepted
    assert claim.amount_cents is None
    assert "1 ισχυρισμός απορρίφθηκε" in render(ev, inv.case["alert"])


def test_openai_responses_failed_status_maps_to_api_error():
    raw = {
        "model": "gpt-6-luna",
        "status": "failed",
        "error": {"code": "server_error", "message": "boom"},
        "output": [],
        "usage": {"input_tokens": 10, "output_tokens": 0},
    }
    turn = OpenAIResponsesFormat.parse(raw)
    assert turn.stop == "api_error"
    assert "server_error" in turn.stop_detail


def test_describe_error_redacts_common_secret_patterns():
    err = RuntimeError("Bearer abc.def sk-1234567890 AIzaSySecretKey x-api-key: mysecret123 api_key=foo987")
    text = _describe_error(err)
    for secret in ("abc.def", "1234567890", "SySecretKey", "mysecret123", "foo987"):
        assert secret not in text


def test_load_env_file_does_not_read_parent_repo(tmp_path, monkeypatch):
    parent_env = tmp_path / ".env"
    parent_env.write_text("ANTHROPIC_API_KEY=should_not_load\n", encoding="utf-8")
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    cwd = tmp_path / "empty_cwd"
    cwd.mkdir()
    monkeypatch.setattr(cli, "REPO", fake_repo)
    monkeypatch.chdir(cwd)
    assert cli.load_env_file() is None


def test_retry_helper_retries_transient_errors_only():
    class TransientError(Exception):
        status_code = 429

    class BadRequestError(Exception):
        status_code = 400

    calls = 0

    def flaky():
        nonlocal calls
        calls += 1
        if calls < 3:
            raise TransientError("rate limited")
        return "ok"

    assert _call_with_retry(flaky, (TransientError, BadRequestError), max_retries=3) == "ok"
    assert calls == 3

    calls = 0

    def permanent():
        nonlocal calls
        calls += 1
        raise BadRequestError("bad")

    with pytest.raises(BadRequestError):
        _call_with_retry(permanent, (TransientError, BadRequestError), max_retries=3)
    assert calls == 1


def test_submit_report_rejects_typo_evidence_id_so_agent_can_fix(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_002") as inv:
        st = [inv.source_totals(p).evidence_id for p in (BASE, CUR)]
        typo = st[0] + "6"
        llm = ReplayLLM([
            {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "t1", "name": "check_source_totals", "input": {}}],
             "usage": {"input_tokens": 100, "output_tokens": 50}},
            {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "t2", "name": "submit_report", "input": {
                    "claims": [{"claim_type": "source_change", "stage": "source", "evidence_ids": [typo, st[1]]}]}}],
             "usage": {"input_tokens": 100, "output_tokens": 50}},
            {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "t3", "name": "submit_report", "input": {
                    "claims": [{"claim_type": "source_change", "stage": "source", "evidence_ids": st}]}}],
             "usage": {"input_tokens": 100, "output_tokens": 50}},
        ], provider="anthropic", label="scripted")
        report, agent = run_single_agent(inv, llm, Budget())
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
    assert agent.transcript[1]["tool_results"][0]["is_error"]
    assert typo in agent.transcript[1]["tool_results"][0]["content"]
    assert agent.stop == "submitted" and ev.status == "fully_explained"


def test_team_distinguishes_worker_error_from_timeout(built_dev):
    cases, _ = built_dev

    class BoomLLM:
        provider = "anthropic"
        api_errors = ()

        def describe(self):
            return {"provider": "anthropic", "mode": "boom", "model": "x"}

        async def acreate(self, request):
            raise RuntimeError("unexpected crash")

    orch = ReplayLLM([
        {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "assign_tasks", "input": {
                "reason": "test", "tasks": [{"worker": "data", "question": "q"}]}}],
         "usage": {"input_tokens": 100, "output_tokens": 50}},
        {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t2", "name": "submit_report", "input": {"claims": []}}],
         "usage": {"input_tokens": 100, "output_tokens": 50}},
    ], provider="anthropic", label="scripted")
    with Investigation(cases / "case_001") as inv:
        _, run = run_team(inv, {"orchestrator": orch, "data": BoomLLM(), "pipeline": BoomLLM()}, Budget())
    assert run.findings[0]["status"] == "worker_error"
    assert "unexpected crash" in run.findings[0]["detail"]
    assert any(e["event"] == "worker_error" for e in run.trace)


def test_arun_team_works_inside_running_event_loop(built_dev):
    cases, _ = built_dev
    submit = {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t1", "name": "submit_report", "input": {"claims": []}}],
        "usage": {"input_tokens": 10, "output_tokens": 10}}
    worker_report = {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t2", "name": "report_finding", "input": {"finding": "none", "evidence_ids": []}}],
        "usage": {"input_tokens": 10, "output_tokens": 10}}

    async def go():
        with Investigation(cases / "case_001") as inv:
            llms = {
                "orchestrator": ReplayLLM([submit], provider="anthropic", label="scripted-orch"),
                "data": ReplayLLM([worker_report], provider="anthropic", label="scripted-data"),
                "pipeline": ReplayLLM([worker_report], provider="anthropic", label="scripted-pipe"),
            }
            _, run = await arun_team(inv, llms, Budget(usage=Usage()), mode="fixed")
            return run

    res = asyncio.run(go())
    assert res.stop == "submitted"


def test_join_inspection_computes_exact_duplication_when_net_cents_vary(tmp_path):
    """If duplicate rows have different net_cents, exact duplication = sum(downstream) - sum(upstream)."""
    db = tmp_path / "snapshot.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table main.stg_orders (order_id varchar, business_date date, net_cents bigint, store_id int, store_code varchar)")
    con.execute("create table main.stg_stores (store_id int, store_code varchar)")
    con.execute("create table main.int_orders_with_store (order_id varchar, business_date date, net_cents bigint, store_id int, store_code varchar)")
    con.execute("insert into main.stg_stores values (1, 'GR-001')")
    con.execute("insert into main.stg_orders values ('o1', '2026-11-30', 1000, 1, 'GR-001')")
    con.execute("insert into main.int_orders_with_store values ('o1', '2026-11-30', 1000, 1, 'GR-001'), ('o1', '2026-11-30', 1500, 1, 'GR-001')")
    con.close()
    (tmp_path / "case.json").write_text(json.dumps({
        "case_id": "dup_vary", "snapshot": "snapshot.duckdb",
        "alert": {"metric": "daily_net_revenue", "baseline_period": BASE, "current_period": CUR, "delta_cents": 1500},
        "run": {"invocation_id": "r1"}, "deployments": [],
    }), encoding="utf-8")
    with Investigation(tmp_path) as inv:
        ev = inv.join_inspection(INT, CUR)
    assert ev.status == "ok"
    assert ev.result["duplicated_rows"] == 1
    assert ev.result["duplicated_cents"] == 1500
