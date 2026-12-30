"""Section 5: orchestrator + data worker + pipeline worker on LangGraph, with scripted models.

Completion tests:
  - the trace shows which finding triggered the recheck;
  - in a simple case the team stops as soon as the evidence is sufficient;
  - when a worker times out, findings already returned are kept.
"""

import pytest

from dii.agents.llm import Budget, ReplayLLM
from dii.agents.team import FIXED_TASKS, run_team
from dii.claims import evaluate, render
from dii.evidence import Investigation
from dii.grading import grade, load_solution

BASE, CUR = "2026-11-23", "2026-11-30"
INT = "int_orders_with_store"


def msg(*blocks, stop="tool_use", tokens=(1000, 200), delay=None):
    m = {"id": "msg_x", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": stop,
         "content": list(blocks), "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1],
                                            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}
    if delay:
        m["_delay_s"] = delay
    return m


_ids = iter(range(1, 10_000))


def call(name, **inp):
    return {"type": "tool_use", "id": f"tu_{next(_ids)}", "name": name, "input": inp}


def scripted(script):
    return {role: ReplayLLM(responses, provider="anthropic", label=f"scripted-{role}")
            for role, responses in script.items()}


def ev_ids(case_dir):
    with Investigation(case_dir) as inv:
        return {
            "st": [inv.source_totals(p).evidence_id for p in (BASE, CUR)],
            "stages": [inv.stage_totals(p).evidence_id for p in (BASE, CUR)],
            "diff": [inv.model_diff(INT).evidence_id],
            "vc": [inv.version_comparison(INT, p).evidence_id for p in (BASE, CUR)],
        }


def run(case_dir, script, solutions, **kw):
    with Investigation(case_dir) as inv:
        budget = Budget()
        report, team = run_team(inv, scripted(script), budget, **kw)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        g = grade(ev, load_solution(solutions, inv.case["case_id"]))
        text = render(ev, inv.case["alert"])
    return team, ev, g, budget, text


def demo_script(ids, with_control=True):
    """The plan's demo: pipeline finds the JOIN change, data finds the loss at that stage,
    the orchestrator asks to isolate the key change on today's data, the check recovers EUR 11,000."""
    source_claim = (
        {"claim_type": "source_change", "stage": "source", "evidence_ids": ids["st"]} if with_control else
        {"claim_type": "insufficient_evidence", "stage": "loaded", "evidence_ids": ids["st"],
         "missing_observation": "source_control.daily_totals",
         "compatible_explanations": ["source_change", "load_loss"]})
    return {
        "orchestrator": [
            msg(call("assign_tasks", reason="Locate the drop and list the changes.", tasks=[
                {"worker": "data", "question": "At which stage and period does the drop appear; does the source agree?"},
                {"worker": "pipeline", "question": "What changed in the models since the baseline?"}])),
            msg(call("assign_tasks", reason="The JOIN key changed and the loss appears at the same stage: "
                                            "isolate the key change on today's data.",
                     triggered_by=["F1.pipeline", "F1.data"],
                     tasks=[{"worker": "pipeline", "question": "Isolate the JOIN key change in "
                                                               "int_orders_with_store on the same data, both periods."}])),
            msg(call("submit_report", claims=[
                {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": ids["diff"] + ids["vc"]},
                source_claim])),
        ],
        "data": [
            msg(call("compare_metric"), call("check_source_totals")),
            msg(call("report_finding", finding="Loaded drops EUR 7,000 and matches the source; a further EUR 11,000 "
                                               "is lost at int_orders_with_store on the current day.",
                     evidence_ids=ids["stages"] + ids["st"],
                     open_question="Why does int_orders_with_store lose EUR 11,000?")),
        ],
        "pipeline": [
            msg(call("get_model_diff", model=INT)),
            msg(call("report_finding", finding="int_orders_with_store changed its JOIN key from store_id to store_code.",
                     evidence_ids=ids["diff"], open_question="How much does the key change cost on the same data?")),
            msg(call("compare_model_versions", model=INT)),
            msg(call("report_finding", finding="On the same data the new key loses EUR 11,000 on the current day "
                                               "and nothing on the baseline day.", evidence_ids=ids["vc"])),
        ],
    }


# -- the demo -------------------------------------------------------------------------------------------


def test_demo_attributes_11k_to_pipeline_and_7k_to_source(built_team):
    cases, solutions = built_team
    ids = ev_ids(cases / "case_004")
    team, ev, g, budget, text = run(cases / "case_004", demo_script(ids), solutions)
    assert team.stop == "submitted" and team.rounds == 2
    amounts = {(v.claim.claim_type, v.claim.amount_cents) for v in ev.accepted}
    assert amounts == {("pipeline_join_change", -1_100_000), ("source_change", -700_000)}
    assert g["success"] and ev.unexplained_cents == 0
    assert "-€11.000,00" in text and "-€7.000,00" in text
    # one budget for every agent of the run
    assert budget.usage.calls == 3 + 2 + 4 and budget.usage.total_tokens == 9 * 1200


def test_trace_shows_which_finding_triggered_the_recheck(built_team):
    cases, solutions = built_team
    team, _, _, _, _ = run(cases / "case_004", demo_script(ev_ids(cases / "case_004")), solutions)
    events = [(e["round"], e["actor"], e["event"]) for e in team.trace]
    assert events[0] == (1, "orchestrator", "assign")
    recheck = next(e for e in team.trace if e["event"] == "recheck")
    assert recheck["triggered_by"] == ["F1.pipeline", "F1.data"]
    assert "isolate the key change" in recheck["reason"]
    found = {e["finding_id"]: e["seq"] for e in team.trace if e["event"] == "finding"}
    assert all(found[f] < recheck["seq"] for f in recheck["triggered_by"])  # triggered by earlier findings
    assert all(isinstance(e.get("elapsed_s"), float) and e["elapsed_s"] >= 0 for e in team.trace)
    assert team.trace[-1]["event"] == "submit"
    f2 = next(f for f in team.findings if f["finding_id"] == "F2.pipeline")
    assert f2["status"] == "ok" and f2["tool_calls"][0]["tool"] == "compare_model_versions"


def test_hidden_source_leaves_7k_unexplained(built_team):
    cases, solutions = built_team
    ids = ev_ids(cases / "case_005")
    team, ev, g, _, text = run(cases / "case_005", demo_script(ids, with_control=False), solutions)
    assert g["success"]
    assert {(v.claim.claim_type, v.claim.amount_cents) for v in ev.accepted if v.claim.claim_type != "insufficient_evidence"} \
        == {("pipeline_join_change", -1_100_000)}
    assert ev.unexplained_cents == -700_000 and ev.status == "partially_explained"
    assert "source_control.daily_totals" in text


# -- stopping, limits, timeouts --------------------------------------------------------------------------


def test_simple_case_stops_after_one_round(built):
    cases, solutions = built
    ids = ev_ids(cases / "case_002")
    team, ev, g, budget, _ = run(cases / "case_002", {
        "orchestrator": [
            msg(call("assign_tasks", reason="Check the source first.",
                     tasks=[{"worker": "data", "question": "Does the source agree with the load in both periods?"}])),
            msg(call("submit_report", claims=[{"claim_type": "source_change", "stage": "source",
                                               "evidence_ids": ids["st"]}])),
        ],
        "data": [
            msg(call("check_source_totals")),
            msg(call("report_finding", finding="The source itself dropped EUR 18,000 and matches the load.",
                     evidence_ids=ids["st"])),
        ],
        "pipeline": [],
    }, solutions)
    assert g["success"] and team.rounds == 1
    assert [e["event"] for e in team.trace] == ["assign", "finding", "submit"]
    assert team.transcripts["pipeline"] == [] and budget.usage.calls == 4


def test_worker_timeout_keeps_the_other_finding(built):
    cases, solutions = built
    ids = ev_ids(cases / "case_001")
    team, ev, g, _, _ = run(cases / "case_001", {
        "orchestrator": [
            msg(call("assign_tasks", reason="In parallel.", tasks=[
                {"worker": "data", "question": "Where does the drop appear?"},
                {"worker": "pipeline", "question": "What changed and what does it cost on the same data?"}])),
            msg(call("submit_report", claims=[{"claim_type": "pipeline_join_change", "stage": INT,
                                               "evidence_ids": ids["diff"] + ids["vc"]}],
                     notes="The data worker timed out; its question is still open.")),
        ],
        "data": [msg(call("compare_metric"), delay=5)],  # never answers in time
        "pipeline": [
            msg(call("get_model_diff", model=INT), call("compare_model_versions", model=INT)),
            msg(call("report_finding", finding="JOIN key change loses EUR 18,000 on the same data.",
                     evidence_ids=ids["diff"] + ids["vc"])),
        ],
    }, solutions, worker_timeout_s=1.0)
    by_worker = {f["worker"]: f for f in team.findings}
    assert by_worker["data"]["status"] == "timeout"
    assert by_worker["pipeline"]["status"] == "ok" and by_worker["pipeline"]["evidence_ids"]
    assert any(e["event"] == "timeout" and e["actor"] == "data" for e in team.trace)
    assert team.stop == "submitted" and g["success"]


def test_recheck_needs_a_triggering_finding_and_there_is_no_third_round(built):
    cases, solutions = built
    ids = ev_ids(cases / "case_002")
    data_q = [{"worker": "data", "question": "Does the source agree with the load?"}]
    team, ev, g, _, _ = run(cases / "case_002", {
        "orchestrator": [
            msg(call("assign_tasks", reason="Start.", tasks=data_q)),
            msg(call("assign_tasks", reason="Again.", tasks=data_q)),                         # no triggered_by
            msg(call("assign_tasks", reason="Again.", tasks=data_q, triggered_by=["F9.x"])),  # unknown finding
            msg(call("assign_tasks", reason="Confirm.", tasks=data_q, triggered_by=["F1.data"])),
            msg(call("assign_tasks", reason="Once more.", tasks=data_q, triggered_by=["F2.data"])),  # 3rd round
            msg(call("submit_report", claims=[{"claim_type": "source_change", "stage": "source",
                                               "evidence_ids": ids["st"]}])),
        ],
        "data": [
            msg(call("check_source_totals")),
            msg(call("report_finding", finding="Source dropped.", evidence_ids=ids["st"])),
            msg(call("report_finding", finding="Confirmed.", evidence_ids=ids["st"])),
        ],
        "pipeline": [],
    }, solutions)
    errors = [r["content"] for rec in team.transcripts["orchestrator"] for r in rec["tool_results"] if r["is_error"]]
    assert sum("triggered_by" in e for e in errors) == 2
    assert any("No more rounds" in e for e in errors)
    assert team.rounds == 2 and g["success"]


def test_worker_cannot_use_the_other_workers_tools(built):
    cases, solutions = built
    team, _, _, _, _ = run(cases / "case_001", {
        "orchestrator": [
            msg(call("assign_tasks", reason="x", tasks=[{"worker": "data", "question": "q"}])),
            msg(call("submit_report", claims=[])),
        ],
        "data": [
            msg(call("get_model_diff", model=INT)),
            msg(call("report_finding", finding="nothing", evidence_ids=["ev_made_up"])),
        ],
        "pipeline": [],
    }, solutions)
    first = team.transcripts["data"][0]["tool_results"][0]
    assert first["is_error"] and "not available to the data worker" in first["content"]
    f = team.findings[0]
    assert f["evidence_ids"] == [] and f["unknown_evidence_ids"] == ["ev_made_up"]


def test_team_budget_stops_every_agent(built):
    cases, solutions = built
    with Investigation(cases / "case_001") as inv:
        budget = Budget(max_total_tokens=1500)
        report, team = run_team(inv, scripted({
            "orchestrator": [msg(call("assign_tasks", reason="x", tasks=[
                {"worker": "data", "question": "q"}, {"worker": "pipeline", "question": "q"}]))],
            "data": [msg(call("compare_metric"))], "pipeline": [msg(call("get_model_diff", model=INT))],
        }), budget)
    assert {f["status"] for f in team.findings} == {"budget_exhausted"}
    assert team.stop == "budget_exhausted" and report.claims == []


# -- architecture B: fixed assignment and synthesis ------------------------------------------------------


def test_fixed_mode_asks_both_workers_once_then_synthesizes(built_team):
    cases, solutions = built_team
    ids = ev_ids(cases / "case_004")
    team, ev, g, _, _ = run(cases / "case_004", {
        "orchestrator": [msg(call("submit_report", claims=[
            {"claim_type": "pipeline_join_change", "stage": INT, "evidence_ids": ids["diff"] + ids["vc"]},
            {"claim_type": "source_change", "stage": "source", "evidence_ids": ids["st"]}]))],
        "data": [
            msg(call("compare_metric"), call("check_source_totals"), call("inspect_join", model=INT)),
            msg(call("report_finding", finding="Source -7,000; int loses 11,000.", evidence_ids=ids["st"])),
        ],
        "pipeline": [
            msg(call("get_model_diff", model=INT), call("compare_model_versions", model=INT)),
            msg(call("report_finding", finding="Key change costs 11,000.", evidence_ids=ids["diff"] + ids["vc"])),
        ],
    }, solutions, mode="fixed")
    assert team.rounds == 1 and g["success"]
    assert [(e["actor"], e["event"]) for e in team.trace][0] == ("orchestrator", "assign")
    assert {f["question"] for f in team.findings} == set(FIXED_TASKS.values())
    assert all(e["event"] != "recheck" for e in team.trace)


def test_cli_replays_a_team_run_offline(built_team, tmp_path, monkeypatch, capsys):
    from dii.agents import cli

    cases, solutions = built_team
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with Investigation(cases / "case_004") as inv:
        budget = Budget()
        report, team = run_team(inv, scripted(demo_script(ev_ids(cases / "case_004"))), budget)
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        cli.save_run(tmp_path / "orig", inv, team, budget, report, ev, None)
    cli.main([str(cases / "case_004"), "--arch", "team", "--replay", str(tmp_path / "orig" / "transcript.json"),
              "--out", str(tmp_path / "runs"), "--label", "r1", "--solutions", str(solutions)])
    out = tmp_path / "runs" / "case_004" / "team_dynamic" / "r1"
    assert (out / "trace.json").exists() and (out / "grade.json").exists()
    printed = capsys.readouterr().out
    assert "identical to the recording" in printed and "triggered by F1.pipeline, F1.data" in printed
    assert "grade: success=True" in printed
    with pytest.raises(SystemExit, match="--arch team"):
        cli.main([str(cases / "case_004"), "--arch", "single", "--replay", str(out / "transcript.json")])


@pytest.mark.parametrize("delay", [False, True])
def test_orchestrator_only_resolves_published_worker_aliases(built, delay):
    cases, solutions = built
    invalid = {"claim_type": "source_change", "stage": "source", "evidence_ids": ["P1"]}
    valid = {"claim_type": "source_change", "stage": "source", "evidence_ids": ["D1", "D2"]}
    scripts = {
        "orchestrator": [msg(call("submit_report", claims=[invalid])),
                         msg(call("submit_report", claims=[valid]))],
        "data": [msg(call("check_source_totals"), delay=0.05 if delay else None),
                 msg(call("report_finding", finding="source fell", evidence_ids=["D1", "D2"]))],
        "pipeline": [msg(call("get_lineage_and_runs", model=INT), delay=None if delay else 0.05),
                     msg(call("report_finding", finding="No evidence cited", evidence_ids=[]))],
    }
    llms = {role: ReplayLLM(responses, provider="anthropic", reference_version=2)
            for role, responses in scripts.items()}
    with Investigation(cases / "case_002") as inv:
        report, run = run_team(inv, llms, Budget(), mode="fixed")
        ev = evaluate(report, inv.evidence, inv.case, inv.snapshot_sha256)
        assert grade(ev, load_solution(solutions, "case_002"))["success"]
    assert run.transcripts["orchestrator"][0]["tool_results"][0]["is_error"]
    assert '"P1"' in run.transcripts["pipeline"][0]["tool_results"][0]["content"]
    assert report.claims[0].evidence_ids == ev_ids(cases / "case_002")["st"]
