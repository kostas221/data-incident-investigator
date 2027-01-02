"""Section 6: the evaluation harness, offline (scripted models, no API key)."""

import argparse
import json

import pytest

from dii import eval as ev_mod
from dii.agents.llm import ReplayLLM
from dii.claims import Claim, Report, evaluate
from dii.evidence import Investigation

BASE, CUR = "2026-11-23", "2026-11-30"


def msg(*blocks, tokens=(1000, 200)):
    return {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "tool_use",
            "content": list(blocks), "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1],
                                               "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}


def call(i, name, **inp):
    return {"type": "tool_use", "id": f"tu_{i}", "name": name, "input": inp}


# -- statistics and summary ------------------------------------------------------------------------------


def test_sign_test():
    assert ev_mod.sign_test(0, 0) == 1.0
    assert ev_mod.sign_test(5, 0) == pytest.approx(2 / 32)
    assert ev_mod.sign_test(3, 3) == 1.0


def test_summary_counts_per_case_and_compares_architectures():
    rows = []
    for case, single, team in [("c1", [1, 1, 1], [1, 1, 1]), ("c2", [0, 0, 1], [1, 1, 1]), ("c3", [0, 0, 0], [1, 0, 1])]:
        for arch, outcomes in (("single", single), ("team", team)):
            for k, ok in enumerate(outcomes, 1):
                rows.append({"case_id": case, "family": case, "arch": arch, "attempt": k, "success": bool(ok),
                             "diagnosis_correct": bool(ok), "amount_error_cents": 0 if ok else 100, "stop": "submitted",
                             "recheck": arch == "team" and k == 1, "tokens": 1000, "cost_usd": 0.01,
                             "unpriced_calls": 0, "seconds": 1.0, "run_dir": "x"})
    s = ev_mod.summarize(rows, {"label": "t"})
    assert s["per_case"]["c2"] == {"single": "1/3", "team": "3/3"}
    assert s["per_arch"]["team"]["success"] == 8 and s["per_arch"]["single"]["success"] == 4
    assert s["per_arch"]["team"]["cost_per_success_usd"] == pytest.approx(0.09 / 8, abs=1e-6)
    assert s["per_arch"]["single"]["failure_rate"] == pytest.approx(5 / 9, abs=1e-4)
    assert s["per_arch"]["team"]["recheck_rate"] == pytest.approx(3 / 9, abs=1e-4)
    comp = s["comparisons"]["team_vs_single"]
    assert {k: comp[k] for k in ("cases_better", "cases_worse", "cases_tied", "sign_test_p")} == {
        "cases_better": 2, "cases_worse": 0, "cases_tied": 1, "sign_test_p": 0.5,
    }
    assert {"delta", "ci_low", "ci_high", "significant"} <= set(comp["bootstrap_95ci"])
    md = ev_mod.summary_markdown(s)
    assert "| c2 | 1/3 | 3/3 |" in md and "Αποτυχίες" in md and "Κόστος / επιτυχία" in md


# -- splits and freeze -------------------------------------------------------------------------------------


def test_dev_split_has_the_eight_development_cases():
    ids = [s["case_id"] for s in ev_mod.select_cases("dev", None)]
    assert ids == [f"case_00{i}" for i in range(1, 9)]


def test_a_family_may_not_straddle_the_split(tmp_path, monkeypatch):
    dev, final = tmp_path / "dev", tmp_path / "final"
    dev.mkdir(), final.mkdir()
    (dev / "a.json").write_text(json.dumps({"case_id": "a", "split": "dev", "family": "late_load"}), encoding="utf-8")
    (final / "b.json").write_text(json.dumps({"case_id": "b", "split": "eval", "family": "late_load"}), encoding="utf-8")
    monkeypatch.setattr(ev_mod, "SPEC_DIRS", [dev, final])
    with pytest.raises(SystemExit, match="late_load"):
        ev_mod.select_cases("dev", None)


def test_freeze_detects_changed_prompts(tmp_path, monkeypatch):
    monkeypatch.setattr(ev_mod, "FREEZE_FILE", tmp_path / "freeze.json")
    assert ev_mod.freeze_diff() is None
    ev_mod.freeze()
    assert ev_mod.freeze_diff() == []
    monkeypatch.setattr(ev_mod, "system_prompt", lambda: "a tuned prompt")
    assert ev_mod.freeze_diff() == ["prompt:single"]


def test_eval_split_is_refused_unless_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(ev_mod, "FREEZE_FILE", tmp_path / "missing.json")
    with pytest.raises(SystemExit, match="refused"):
        ev_mod.main(["run", "--split", "eval", "--live", "--model", "m", "--price-in", "1", "--price-out", "1"])


# -- source change together with a load loss (found by case_008) ------------------------------------------


def test_source_change_is_measured_even_when_the_load_also_lost_rows(built_dev):
    from dii.agents.single import CONTRACT

    assert "at least one period" in CONTRACT
    cases, _ = built_dev
    with Investigation(cases / "case_008") as inv:
        st = [inv.source_totals(p).evidence_id for p in (BASE, CUR)]
        rl = [inv.raw_load_totals(p).evidence_id for p in (BASE, CUR)]
        r = Report(inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
                   {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
                   [Claim("source_change", "source", None, st), Claim("load_loss", "loaded", None, rl)])
        e = evaluate(r, inv.evidence, inv.case, inv.snapshot_sha256)
    assert [(v.accepted, v.claim.amount_cents) for v in e.verdicts] == [(True, -400_000), (True, -300_000)]


def test_join_duplication_is_proven_by_inspect_join(built_dev):
    cases, _ = built_dev
    with Investigation(cases / "case_007") as inv:
        ji = [inv.join_inspection("int_orders_with_store", p).evidence_id for p in (BASE, CUR)]
        r = Report(inv.case["case_id"], inv.run_id, inv.snapshot_sha256, inv.metric,
                   {"baseline": BASE, "current": CUR}, inv.case["alert"]["delta_cents"],
                   [Claim("join_duplication", "int_orders_with_store", None, ji)])
        e = evaluate(r, inv.evidence, inv.case, inv.snapshot_sha256)
    assert e.verdicts[0].accepted and e.verdicts[0].claim.amount_cents == 500_000 and e.unexplained_cents == 0


# -- end to end: run, record, replay offline ---------------------------------------------------------------


def test_run_then_replay_reproduces_every_outcome(built_dev, tmp_path):
    cases, solutions = built_dev
    with Investigation(cases / "case_002") as inv:
        st = [inv.source_totals(p).evidence_id for p in (BASE, CUR)]
    good = {"claim_type": "source_change", "stage": "source", "evidence_ids": st}
    scripts = {
        ("single", 1): [msg(call(1, "check_source_totals")), msg(call(2, "submit_report", claims=[good]))],
        ("single", 2): [msg(call(1, "check_source_totals")), msg(call(2, "submit_report", claims=[]))],  # gives up
        ("team", 1): {"orchestrator": [msg(call(1, "assign_tasks", reason="r", tasks=[{"worker": "data", "question": "q"}])),
                                       msg(call(2, "submit_report", claims=[good]))],
                      "data": [msg(call(3, "check_source_totals")),
                               msg(call(4, "report_finding", finding="source dropped", evidence_ids=st))],
                      "pipeline": []},
    }

    def make_llm(spec, arch, attempt):
        s = scripts[(arch, attempt)]
        if isinstance(s, dict):
            return {role: ReplayLLM(r, provider="anthropic", label="scripted") for role, r in s.items()}
        return ReplayLLM(s, provider="anthropic", label="scripted")

    specs = ev_mod.load_specs()
    plan = [(specs["case_002"], "single", 1), (specs["case_002"], "single", 2), (specs["case_002"], "team", 1)]
    args = argparse.Namespace(cases_dir=cases, solutions=solutions, max_total_tokens=150_000, max_cost_usd=1.0,
                              max_eval_cost_usd=None, worker_timeout=30)
    out = tmp_path / "evals" / "first"
    meta = {"label": "first", "split": "dev", "cases": ["case_002"], "attempts": 2, "llm": {"model": "scripted"},
            "max_total_tokens": 150_000, "max_cost_usd": 1.0, "prices_per_mtok": None, "freeze": "not frozen"}
    rows = ev_mod.execute(plan, make_llm, out, args, None, meta)
    s = ev_mod.write_summary(out, rows, meta)
    assert [r["success"] for r in rows] == [True, False, True]
    assert s["per_case"]["case_002"] == {"single": "1/2", "team": "1/1"}
    assert (out / "runs" / "case_002" / "team_dynamic" / "a1" / "trace.json").exists()

    ev_mod.main(["replay", str(out), "--cases-dir", str(cases), "--solutions", str(solutions),
                 "--out", str(tmp_path / "evals"), "--label", "again"])
    replayed = json.loads((tmp_path / "evals" / "again" / "summary.json").read_text(encoding="utf-8"))
    assert replayed["meta"]["reproduced"] == "3/3"
    assert replayed["per_case"] == s["per_case"]


def test_eval_budget_stops_starting_new_runs(built_dev, tmp_path):
    cases, solutions = built_dev
    specs = ev_mod.load_specs()
    plan = [(specs["case_002"], "single", k) for k in (1, 2, 3)]
    expensive = [msg(call(1, "submit_report", claims=[]), tokens=(100_000, 10_000))]  # $0.60 at Opus 5.5 prices
    args = argparse.Namespace(cases_dir=cases, solutions=solutions, max_total_tokens=10**9, max_cost_usd=5.0,
                              max_eval_cost_usd=1.0, worker_timeout=30)
    rows = ev_mod.execute(plan, lambda *a: ReplayLLM(list(expensive), provider="anthropic"), tmp_path / "e", args,
                          None, {"label": "b"})
    assert len(rows) == 2  # $0.60 + $0.60 >= $1.00: the third run never starts
