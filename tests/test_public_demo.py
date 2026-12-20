"""Regression checks against the public, synthetic incident. No API or private dev directories."""
import json
from pathlib import Path

from dii.agents.cli import main
from dii.eval import freeze_diff

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_release_files():
    assert freeze_diff() == []


def test_recorded_team_round_trip(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    demo = ROOT / "demo"
    main([str(demo / "case_004"), "--arch", "team",
          "--replay", str(demo / "recording.json"), "--solutions", str(demo / "answers")])
    assert "tool results identical to the recording" in capsys.readouterr().out
    run = next(tmp_path.glob("runs/case_004/team_dynamic/*"))
    trace = json.loads((run / "trace.json").read_text(encoding="utf-8"))
    assert [item["event"] for item in trace] == ["assign", "finding", "recheck", "finding", "submit"]
    result = json.loads((run / "grade.json").read_text(encoding="utf-8"))
    assert result["success"] and result["amount_error_cents"] == result["unexplained_cents"] == 0
    assert sorted(x[2] for x in result["accepted"]) == [-1100000, -700000]


def test_viewer_data():
    raw = (ROOT / "viewer/data.js").read_text(encoding="utf-8")
    runs = json.loads(raw.removeprefix("window.DII_VIEWER_DATA = ").strip().removesuffix(";"))["runs"]
    assert len({r["id"] for r in runs}) == len(runs) == 6
    assert {r["grade"]["success"] for r in runs} == {True, False}
