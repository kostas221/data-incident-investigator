"""The single agent through the OpenAI Chat Completions format, with a scripted model (no API key)."""

import json

import pytest

from dii.agents import cli
from dii.agents.llm import Budget, OpenAIFormat, ReplayLLM, ToolResult, Usage
from dii.agents.single import run_single_agent
from dii.claims import evaluate
from dii.evidence import Investigation
from dii.grading import grade, load_solution

BASE, CUR = "2026-11-23", "2026-11-30"
INT = "int_orders_with_store"
PRICES = {"input": 2.0, "output": 8.0, "cached": 0.5}


def completion(*calls, content=None, finish=None, prompt=1000, cached=0, completion_tokens=200, refusal=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [
            {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": args}}
            for i, (name, args) in enumerate(calls, 1)
        ]
    if refusal:
        msg["refusal"] = refusal
    return {
        "id": "chatcmpl_x", "object": "chat.completion", "created": 0, "model": "scripted-openai-model",
        "choices": [{"index": 0, "message": msg, "finish_reason": finish or ("tool_calls" if calls else "stop")}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion_tokens,
                  "total_tokens": prompt + completion_tokens, "prompt_tokens_details": {"cached_tokens": cached}},
    }


def c(name, **args):
    return (name, json.dumps(args))


def run(case_dir, responses, solutions, **budget):
    with Investigation(case_dir) as inv:
        b = Budget(usage=Usage(prices=PRICES), **budget)
        report, agent = run_single_agent(inv, ReplayLLM(responses, provider="openai-chat", label="scripted"), b)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        g = grade(ev, load_solution(solutions, inv.case["case_id"]))
    return agent, ev, g, b


def test_case_a_through_openai_format(built):
    cases, solutions = built
    with Investigation(cases / "case_001") as inv:
        diff = inv.model_diff(INT).evidence_id
        vcs = [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)]
    agent, ev, g, b = run(cases / "case_001", [
        completion(c("compare_metric"), c("check_source_totals")),
        completion(c("get_model_diff", model=INT), c("compare_model_versions", model=INT), cached=600),
        completion(c("submit_report", claims=[
            {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": [diff, *vcs]}])),
    ], solutions)
    assert agent.stop == "submitted" and agent.llm["provider"] == "openai-chat"
    assert g["success"] and ev.verdicts[0].claim.amount_cents == -1_800_000
    # Cached prompt tokens are counted once, at the cached price.
    u = b.usage
    assert (u.input_tokens, u.cache_read_input_tokens, u.output_tokens) == (2400, 600, 600)
    assert u.cost_usd == pytest.approx((2400 * 2.0 + 600 * 0.5 + 600 * 8.0) / 1e6)


def test_invalid_json_arguments_return_an_error(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [
        completion(("compare_metric", "{not json")),
        completion(c("submit_report", claims=[])),
    ], solutions)
    first = agent.transcript[0]["tool_results"][0]
    assert first["is_error"] and "not valid JSON" in first["content"]
    assert agent.stop == "submitted"


def test_refusal_and_length_stop_the_run(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [completion(refusal="I can't help with that.")], solutions)
    assert agent.stop == "refusal" and agent.stop_detail == "I can't help with that."
    agent, _, _, _ = run(cases / "case_001", [completion(content="...", finish="length")], solutions)
    assert agent.stop == "max_tokens"


def test_history_uses_chat_completions_shapes():
    chat = OpenAIFormat("system text", [{"name": "t", "description": "d", "input_schema": {"type": "object"}}])
    chat.add_user("alert")
    chat.add_assistant(completion(c("t", x=1)))
    chat.add_tool_results([ToolResult("call_1", "boom", is_error=True)])
    req = chat.request()
    assert req["tools"] == [{"type": "function", "function": {"name": "t", "description": "d",
                                                               "parameters": {"type": "object"}}}]
    assert [m["role"] for m in req["messages"]] == ["system", "user", "assistant", "tool"]
    assert req["messages"][2]["tool_calls"][0]["function"] == {"name": "t", "arguments": '{"x": 1}'}
    assert req["messages"][3] == {"role": "tool", "tool_call_id": "call_1", "content": "ERROR: boom"}


def test_cli_replays_an_openai_transcript(built, tmp_path, monkeypatch):
    cases, solutions = built
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with Investigation(cases / "case_002") as inv:
        st = [inv.source_totals(p).evidence_id for p in (BASE, CUR)]
    responses = [
        completion(c("check_source_totals")),
        completion(c("submit_report", claims=[{"claim_type": "source_change", "stage": "source", "evidence_ids": st}])),
    ]
    with Investigation(cases / "case_002") as inv:
        b = Budget(usage=Usage(prices=PRICES))
        report, agent = run_single_agent(inv, ReplayLLM(responses, provider="openai-chat", label="scripted"), b)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        cli.save_run(tmp_path / "original", inv, agent, b, report, ev, None)
    cli.main([str(cases / "case_002"), "--replay", str(tmp_path / "original" / "transcript.json"),
              "--out", str(tmp_path / "runs"), "--label", "r1", "--solutions", str(solutions)])
    out = tmp_path / "runs" / "case_002" / "single_agent" / "r1"
    run_json = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert run_json["llm"]["provider"] == "openai-chat"
    assert "identical to the recording" in run_json["stop_detail"]
    assert run_json["usage"]["cost_usd"] == pytest.approx(2 * (1000 * 2.0 + 200 * 8.0) / 1e6)
    assert json.loads((out / "grade.json").read_text(encoding="utf-8"))["success"]


@pytest.mark.parametrize("argv, message", [
    (["--live"], "--model"),
    (["--live", "--model", "some-model"], "OPENAI_API_KEY"),
    (["--live", "--model", "some-model", "KEY"], "--price-in"),
    (["--live", "--model", "some-model", "KEY", "--price-in", "1"], "both --price-in and --price-out"),
])
def test_live_openai_run_refuses_to_start_without_model_key_or_prices(built, monkeypatch, tmp_path, argv, message):
    cases, _ = built
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    empty_env = tmp_path / "empty.env"  # never pick up a real .env from the machine running the tests
    empty_env.write_text("", encoding="utf-8")
    if "KEY" in argv:
        argv = [a for a in argv if a != "KEY"]
        monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    with pytest.raises(SystemExit, match=message):
        cli.main([str(cases / "case_001"), *argv, "--env-file", str(empty_env)])


def test_env_file_is_read_without_overriding(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# keys\n"
        'export OPENAI_API_KEY="sk-test-from-file"\n'
        "OTHER_VAR='x y'\n"
        "ALREADY=from-file\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OTHER_VAR", raising=False)
    monkeypatch.setenv("ALREADY", "from-shell")
    assert cli.load_env_file(env) == env
    import os
    assert os.environ["OPENAI_API_KEY"] == "sk-test-from-file"
    assert os.environ["OTHER_VAR"] == "x y"
    assert os.environ["ALREADY"] == "from-shell"
    with pytest.raises(SystemExit):
        cli.load_env_file(tmp_path / "missing.env")


def test_env_value_with_stray_space_is_trimmed(tmp_path, monkeypatch, capsys):
    env = tmp_path / ".env"
    env.write_text('OPENAI_API_KEY="sk-test-trailing-space "\n', encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cli.load_env_file(env)
    import os
    assert os.environ["OPENAI_API_KEY"] == "sk-test-trailing-space"
    out = capsys.readouterr().out
    assert "removed spaces" in out and "sk-test" not in out


def test_connection_error_shows_cause_but_never_the_key():
    from dii.agents.single import _describe_error

    try:
        try:
            raise ValueError("Illegal header value b'Bearer sk-proj-SECRETVALUE123 '")
        except ValueError as inner:
            raise ConnectionError("Connection error.") from inner
    except ConnectionError as e:
        text = _describe_error(e)
    assert "Illegal header value" in text and "SECRETVALUE" not in text and "<redacted>" in text
