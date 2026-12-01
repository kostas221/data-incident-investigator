"""The single agent through the OpenAI Responses API format (the default for --provider openai).

Scripted responses are validated against the SDK's own `Response` model first, so the tests exercise
the same shape a live call returns.
"""

import json

import pytest
from openai.types.responses import Response

from dii.agents.llm import Budget, OpenAIResponsesFormat, ReplayLLM, ToolResult, Usage
from dii.agents.single import run_single_agent
from dii.claims import evaluate
from dii.evidence import Investigation
from dii.grading import grade, load_solution

BASE, CUR = "2026-11-23", "2026-11-30"
INT = "int_orders_with_store"
PRICES = {"input": 0.10, "output": 2.0, "cached": 0.01}


def response(*items, status="completed", reason=None, tokens=(1000, 200), cached=0, written=0):
    raw = {
        "id": "resp_x", "object": "response", "created_at": 0, "model": "gpt-6-luna",
        "status": status, "output": list(items), "parallel_tool_calls": True, "tool_choice": "auto",
        "tools": [], "error": None, "incomplete_details": {"reason": reason} if reason else None,
        "instructions": None, "metadata": {}, "temperature": None, "top_p": None,
        "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1], "total_tokens": sum(tokens),
                  "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
                  "output_tokens_details": {"reasoning_tokens": 0}},
    }
    return Response.model_validate(raw).model_dump(mode="json", exclude_none=True)


def reasoning(i):
    return {"type": "reasoning", "id": f"rs_{i}", "summary": []}


def fcall(i, name, **args):
    return {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}", "name": name,
            "arguments": json.dumps(args), "status": "completed"}


def message(text):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def run(case_dir, responses, solutions):
    with Investigation(case_dir) as inv:
        b = Budget(usage=Usage(prices=PRICES))
        report, agent = run_single_agent(inv, ReplayLLM(responses, provider="openai", label="scripted"), b)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        g = grade(ev, load_solution(solutions, inv.case["case_id"]))
    return agent, ev, g, b


def test_case_a_through_responses_api(built):
    cases, solutions = built
    with Investigation(cases / "case_001") as inv:
        diff = inv.model_diff(INT).evidence_id
        vcs = [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)]
    agent, ev, g, b = run(cases / "case_001", [
        response(reasoning(1), fcall(1, "compare_metric"), fcall(2, "check_source_totals")),
        response(reasoning(2), fcall(3, "get_model_diff", model=INT), fcall(4, "compare_model_versions", model=INT),
                 cached=800),
        response(reasoning(3), message("The JOIN key change explains the loss."),
                 fcall(5, "submit_report", claims=[
                     {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": [diff, *vcs]}])),
    ], solutions)
    assert agent.stop == "submitted" and agent.llm["provider"] == "openai"
    assert g["success"] and ev.verdicts[0].claim.amount_cents == -1_800_000
    u = b.usage
    assert (u.input_tokens, u.cache_read_input_tokens, u.output_tokens) == (2200, 800, 600)
    assert u.cost_usd == pytest.approx((2200 * 0.10 + 800 * 0.01 + 600 * 2.0) / 1e6)


def test_input_carries_reasoning_and_calls_back():
    chat = OpenAIResponsesFormat("system", [{"name": "t", "description": "d", "input_schema": {"type": "object"}}])
    chat.add_user("alert")
    raw = response(reasoning(1), fcall(1, "t", x=1))
    chat.add_assistant(raw)
    chat.add_tool_results([ToolResult("call_1", "boom", is_error=True)])
    req = chat.request()
    assert req["instructions"] == "system"
    assert req["tools"] == [{"type": "function", "name": "t", "description": "d", "parameters": {"type": "object"}}]
    assert [i.get("type", i.get("role")) for i in req["input"]] == ["user", "reasoning", "function_call",
                                                                    "function_call_output"]
    assert req["input"][-1] == {"type": "function_call_output", "call_id": "call_1", "output": "ERROR: boom"}


def test_incomplete_and_refusal(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [response(reasoning(1), status="incomplete",
                                                       reason="max_output_tokens")], solutions)
    assert agent.stop == "max_tokens"
    refusal = {"type": "message", "id": "msg_r", "role": "assistant", "status": "completed",
               "content": [{"type": "refusal", "refusal": "I can't help with that."}]}
    agent, _, _, _ = run(cases / "case_001", [response(refusal)], solutions)
    assert agent.stop == "refusal" and agent.stop_detail == "I can't help with that."


def test_invalid_arguments_are_returned_as_errors(built):
    cases, solutions = built
    bad = {**fcall(1, "compare_metric"), "arguments": "{oops"}
    agent, _, _, _ = run(cases / "case_001", [
        response(bad),
        response(fcall(2, "submit_report", claims=[])),
    ], solutions)
    assert agent.transcript[0]["tool_results"][0]["is_error"]
    assert agent.stop == "submitted"


def test_cache_writes_are_counted_once_and_priced():
    raw = response(fcall(1, "compare_metric"), tokens=(1000, 100), cached=300, written=200)
    turn = OpenAIResponsesFormat.parse(raw)
    assert turn.usage == {"input": 500, "output": 100, "cache_read": 300, "cache_write": 200}
    u = Usage(prices={**PRICES, "cache_write": 0.125})
    u.add(turn)
    assert u.total_tokens == 1100
    assert u.cost_usd == pytest.approx((500 * 0.10 + 100 * 2.0 + 300 * 0.01 + 200 * 0.125) / 1e6)
