"""Section 4: the single agent, end to end on A, B and B without the source total.

No API key: a scripted model returns the responses a real model would. Evidence ids are deterministic,
so the script can cite them. The loop, tools, evaluator and grading are the real ones.
"""

import json

import pytest

from dii.agents import cli
from dii.agents.llm import Budget, ReplayLLM
from dii.agents.single import alert_message, run_single_agent, system_prompt
from dii.baseline import investigate_case
from dii.claims import evaluate
from dii.evidence import Investigation
from dii.grading import grade, load_solution

BASE, CUR = "2026-11-23", "2026-11-30"
INT, FCT = "int_orders_with_store", "fct_daily_revenue"


def msg(*blocks, stop="tool_use", tokens=(1000, 200)):
    return {
        "id": "msg_x", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "stop_reason": stop, "content": list(blocks),
        "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1],
                  "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
    }


def call(i, name, **inp):
    return {"type": "tool_use", "id": f"tu_{i}", "name": name, "input": inp}


def text(t):
    return {"type": "text", "text": t}


def ids(case_dir, fn):
    """Evidence ids are deterministic: compute the ones a model would see."""
    with Investigation(case_dir) as inv:
        return fn(inv)


def run(case_dir, responses, solutions, **budget):
    with Investigation(case_dir) as inv:
        b = Budget(**budget)
        report, agent = run_single_agent(inv, ReplayLLM(responses, provider="anthropic", label="scripted"), b)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        g = grade(ev, load_solution(solutions, inv.case["case_id"]))
    return agent, ev, g, b


# -- the three cases, investigated well -----------------------------------------------------------


def test_case_a_join_change(built):
    cases, solutions = built
    diff, vcs = ids(cases / "case_001", lambda inv: (
        inv.model_diff(INT).evidence_id, [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)]))
    agent, ev, g, b = run(cases / "case_001", [
        msg(text("Where does the drop appear?"), call(1, "compare_metric"), call(2, "check_source_totals")),
        msg(call(3, "get_model_diff", model=INT), call(4, "compare_model_versions", model=INT)),
        msg(call(5, "get_model_diff", model=FCT), call(6, "compare_model_versions", model=FCT)),
        msg(call(7, "submit_report", claims=[
            {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": [diff, *vcs]}])),
    ], solutions)
    assert agent.stop == "submitted" and agent.turns == 4 and len(agent.tool_calls) == 6
    assert [v.accepted for v in ev.verdicts] == [True]
    assert ev.verdicts[0].claim.amount_cents == -1_800_000  # computed by code, not stated by the agent
    assert g["success"] and g["diagnosis_correct"] and g["amount_error_cents"] == 0
    assert b.usage.total_tokens == 4 * 1200
    assert b.usage.cost_usd == pytest.approx(4 * (1000 * 4 + 200 * 20) / 1e6)


def test_case_b_source_change(built):
    cases, solutions = built
    st = ids(cases / "case_002", lambda inv: [inv.source_totals(p).evidence_id for p in (BASE, CUR)])
    agent, ev, g, _ = run(cases / "case_002", [
        msg(call(1, "check_source_totals"), call(2, "compare_model_versions", model=INT)),
        msg(call(3, "submit_report", claims=[{"claim_type": "source_change", "stage": "source", "evidence_ids": st}],
                 notes="The commercial reason for the drop is a separate question.")),
    ], solutions)
    assert agent.stop == "submitted" and g["success"]
    assert agent.notes.startswith("The commercial reason")


def test_case_b_without_control_names_the_gap(built):
    cases, solutions = built
    st = ids(cases / "case_003", lambda inv: [inv.source_totals(p).evidence_id for p in (BASE, CUR)])
    agent, ev, g, _ = run(cases / "case_003", [
        msg(call(1, "compare_metric"), call(2, "check_source_totals")),
        msg(call(3, "submit_report", claims=[{
            "claim_type": "insufficient_evidence", "stage": "loaded", "evidence_ids": st,
            "missing_observation": "source_control.daily_totals",
            "compatible_explanations": ["source_change", "load_loss"]}])),
    ], solutions)
    assert g["success"] and ev.status == "unexplained" and ev.unexplained_cents == -1_800_000
    assert g["missing_named"] == ["source_control.daily_totals"]


# -- investigated badly: graded as failures -------------------------------------------------------


def test_red_herring_is_rejected_and_graded_wrong(built):
    cases, solutions = built
    vcs = ids(cases / "case_001", lambda inv: [inv.version_comparison(FCT, p).evidence_id for p in (BASE, CUR)])
    agent, ev, g, _ = run(cases / "case_001", [
        msg(call(1, "compare_model_versions", model=FCT)),
        msg(call(2, "submit_report", claims=[{"claim_type": "pipeline_change", "stage": FCT, "evidence_ids": vcs}])),
    ], solutions)
    assert not ev.verdicts[0].accepted
    assert not g["success"] and not g["diagnosis_correct"] and g["amount_error_cents"] == 1_800_000


def test_source_change_without_control_is_rejected(built):
    cases, solutions = built
    st = ids(cases / "case_003", lambda inv: [inv.source_totals(p).evidence_id for p in (BASE, CUR)])
    _, ev, g, _ = run(cases / "case_003", [
        msg(call(1, "check_source_totals")),
        msg(call(2, "submit_report", claims=[{"claim_type": "source_change", "stage": "source", "evidence_ids": st}])),
    ], solutions)
    assert not ev.verdicts[0].accepted and not g["success"]


def test_overclaiming_both_causes_fails(built):
    """Right cause plus the red herring: the herring is rejected, but the report is still graded wrong."""
    cases, solutions = built
    diff, vi, vf = ids(cases / "case_001", lambda inv: (
        inv.model_diff(INT).evidence_id,
        [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)],
        [inv.version_comparison(FCT, p).evidence_id for p in (BASE, CUR)]))
    _, ev, g, _ = run(cases / "case_001", [
        msg(call(1, "get_model_diff", model=INT), call(2, "compare_model_versions", model=INT),
            call(3, "compare_model_versions", model=FCT)),
        msg(call(4, "submit_report", claims=[
            {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": [diff, *vi]},
            {"claim_type": "pipeline_change", "stage": FCT, "evidence_ids": vf}])),
    ], solutions)
    assert [v.accepted for v in ev.verdicts] == [True, False]
    assert ev.unexplained_cents == 0 and not g["diagnosis_correct"]


# -- loop behaviour ------------------------------------------------------------------------------


def test_amounts_in_submission_are_refused_then_resubmitted(built):
    cases, solutions = built
    st = ids(cases / "case_002", lambda inv: [inv.source_totals(p).evidence_id for p in (BASE, CUR)])
    claim = {"claim_type": "source_change", "stage": "source", "evidence_ids": st}
    agent, _, g, _ = run(cases / "case_002", [
        msg(call(1, "check_source_totals")),
        msg(call(2, "submit_report", claims=[{**claim, "amount_cents": -1_800_000}])),
        msg(call(3, "submit_report", claims=[claim])),
    ], solutions)
    first = agent.transcript[1]["tool_results"][0]
    assert first["is_error"] and "do not include amounts" in first["content"]
    assert agent.stop == "submitted" and g["success"]


def test_invalid_tool_arguments_return_an_error_and_the_loop_continues(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [
        msg(call(1, "inspect_join"), call(2, "compare_metric", periods=["2026-11-30"], extra=1)),
        msg(call(3, "submit_report", claims=[])),
    ], solutions)
    results = agent.transcript[0]["tool_results"]
    assert all(r["is_error"] for r in results)
    assert agent.stop == "submitted"


def test_token_budget_stops_the_run(built):
    cases, solutions = built
    agent, ev, g, b = run(cases / "case_001", [
        msg(call(1, "compare_metric"), tokens=(5000, 500)),
        msg(call(2, "submit_report", claims=[])),
    ], solutions, max_total_tokens=5000)
    assert agent.stop == "budget_exhausted" and agent.turns == 1
    assert ev.status == "unexplained" and not g["success"]


def test_cost_budget_stops_the_run(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [
        msg(call(1, "compare_metric"), tokens=(100_000, 10_000)),  # $0.40 + $0.20
        msg(call(2, "submit_report", claims=[])),
    ], solutions, max_cost_usd=0.50, max_total_tokens=10**9)
    assert agent.stop == "budget_exhausted" and "cost budget" in agent.stop_detail


def test_no_submission_after_one_reminder(built):
    cases, solutions = built
    agent, ev, _, _ = run(cases / "case_001", [
        msg(text("I think it is the join."), stop="end_turn"),
        msg(text("Still the join."), stop="end_turn"),
    ], solutions)
    assert agent.stop == "no_submission" and agent.turns == 2 and ev.verdicts == []


def test_refusal_stops_the_run(built):
    cases, solutions = built
    agent, _, _, _ = run(cases / "case_001", [msg(stop="refusal")], solutions)
    assert agent.stop == "refusal"


# -- prompt hygiene, CLI replay, and the deterministic baseline ------------------------------------


def test_prompt_does_not_leak_the_solution(built):
    cases, _ = built
    case = json.loads((cases / "case_001" / "case.json").read_text(encoding="utf-8"))
    prompt = system_prompt() + alert_message(case)
    for leak in ("store_code_key", "add_order_count", "red_herring", "diagnosis", "cte_refactor"):
        assert leak not in prompt


def test_cli_replays_a_recorded_run_without_api_key(built, tmp_path, monkeypatch, capsys):
    cases, solutions = built
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    st = ids(cases / "case_002", lambda inv: [inv.source_totals(p).evidence_id for p in (BASE, CUR)])
    responses = [
        msg(call(1, "check_source_totals")),
        msg(call(2, "submit_report", claims=[{"claim_type": "source_change", "stage": "source", "evidence_ids": st}])),
    ]
    with Investigation(cases / "case_002") as inv:
        b = Budget()
        report, agent = run_single_agent(inv, ReplayLLM(responses, provider="anthropic", label="scripted"), b)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        cli.save_run(tmp_path / "original", inv, agent, b, report, ev, None)

    cli.main([str(cases / "case_002"), "--replay", str(tmp_path / "original" / "transcript.json"),
              "--out", str(tmp_path / "runs"), "--label", "r1", "--solutions", str(solutions)])
    out_dir = tmp_path / "runs" / "case_002" / "single_agent" / "r1"
    saved = {p.name for p in out_dir.iterdir()}
    assert {"transcript.json", "run.json", "report.json", "evaluation.json", "report.txt", "grade.json",
            "evidence"} <= saved
    assert json.loads((out_dir / "grade.json").read_text(encoding="utf-8"))["success"]
    assert "identical to the recording" in json.loads((out_dir / "run.json").read_text(encoding="utf-8"))["stop_detail"]
    assert "grade: success=True" in capsys.readouterr().out


def test_cli_live_without_key_explains_what_to_do(built, monkeypatch):
    cases, _ = built
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        cli.main([str(cases / "case_001"), "--live", "--provider", "anthropic"])


@pytest.mark.parametrize("case_id", ["case_001", "case_002", "case_003"])
def test_deterministic_baseline_solves_every_case(built, case_id):
    cases, solutions = built
    report, evidence, case, sha = investigate_case(cases / case_id)
    g = grade(evaluate(report, evidence, case, sha), load_solution(solutions, case_id))
    assert g["success"], g


def test_contract_says_where_ruled_out_causes_go():
    assert "ruled out" in system_prompt() and "notes" in system_prompt()


def test_alias_still_requires_evidence_from_correct_period_and_limits_correction(built):
    cases, _ = built
    with Investigation(cases / "case_002") as inv:
        responses = [
            msg(call(1, "check_source_totals", periods=["2026-11-16", CUR])),
            msg(call(2, "submit_report", claims=[{"claim_type": "source_change", "stage": "source",
                                                "evidence_ids": ["E1", "E2"]}])),
        ]
        llm = ReplayLLM(responses, provider="anthropic", reference_version=2)
        report, run = run_single_agent(inv, llm, Budget())
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        assert run.stop == "submitted"
        assert not ev.verdicts[0].accepted
        assert ev.unexplained_cents == inv.case["alert"]["delta_cents"]

        responses = [
            msg(call(1, "submit_report", claims=[])),
            msg(call(2, "submit_report", claims=[])),
        ]
        llm = ReplayLLM(responses, provider="anthropic", reference_version=2)
        report, run = run_single_agent(inv, llm, Budget())
        assert run.stop == "invalid_submission" and llm.i == 2 and not report.claims
        assert "evidence gap" in run.transcript[0]["tool_results"][0]["content"]
