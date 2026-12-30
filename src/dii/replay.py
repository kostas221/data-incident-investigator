"""Compare the persisted evidence and decisions of an offline replay."""

from __future__ import annotations

import json
import re
from pathlib import Path

from dii.agents.evidence_refs import REFERENCE_VERSION
from dii.agents.llm import FORMATS


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def reference_version(transcript: dict) -> int:
    if transcript.get("schema_version", 1) not in (1, 2):
        raise SystemExit("Unsupported transcript schema version")
    version = transcript.get("reference_version", 1)
    if type(version) is not int or version not in (1, REFERENCE_VERSION):
        raise SystemExit("Unsupported evidence reference version")
    return version


def _evidence_key(item: dict) -> str:
    fields = ("kind", "metric", "stage", "period", "params")
    return json.dumps([item[field] for field in fields], sort_keys=True, ensure_ascii=False)


def _record(path: Path) -> dict:
    report = read_json(path / "report.json")
    evidence = list(map(read_json, (path / "evidence").glob("*.json")))
    ids = {ev["evidence_id"]: _evidence_key(ev) for ev in evidence}

    def normalize(value):
        if isinstance(value, dict):
            return {k: ("<run>" if k == "run_id" and v == report["run_id"] else normalize(v))
                    for k, v in value.items()}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, str):
            return re.sub(r"\bev_[0-9a-f]{16}\b", lambda m: ids.get(m[0], m[0]), value)
        return value

    transcript = read_json(path / "transcript.json")
    parser = FORMATS[transcript.get("llm", {}).get("provider", "anthropic")]

    def calls(entries):
        result = []
        call_ids = {}
        for turn, entry in enumerate(entries):
            for index, call in enumerate(parser.parse(entry["response"]).tool_calls):
                call_ids[call.id] = (turn, index, call.name)
            tools = []
            for tool in entry["tool_results"]:
                content = tool["content"]
                try:
                    content = json.loads(content)
                except (TypeError, ValueError):
                    pass
                # Normalize opaque provider IDs while preserving their association with calls.
                tools.append(normalize({**tool, "content": content, "id": call_ids.get(tool["id"], tool["id"])}))
            result.append({"tool_results": tools, **{
                key: normalize(entry[key]) for key in ("round", "task_id", "fixed_findings") if key in entry
            }})
        return result

    run = read_json(path / "run.json")
    parts = {
        "case and architecture": [transcript["case_id"], transcript["architecture"]],
        "evidence reference version": reference_version(transcript),
        "stop reason": run["stop"],
        "report": normalize(report),
        "evaluation": normalize(read_json(path / "evaluation.json")),
        "evidence": [normalize(ev) for ev in sorted(evidence, key=_evidence_key)],
        "tool results": ({role: calls(entries) for role, entries in transcript["roles"].items()}
                         if "roles" in transcript else calls(transcript["calls"])),
    }
    if transcript["architecture"] == "baseline":
        parts["baseline tool calls"] = normalize(transcript["tool_calls"])
    if "findings" in run:
        parts["worker outcomes"] = sorted(
            (normalize({k: f[k] for k in ("finding_id", "status", "evidence_ids", "unknown_evidence_ids")})
             for f in run["findings"]), key=lambda f: f["finding_id"]
        )
    return parts


def compare_run(original: Path, replayed: Path) -> str | None:
    required = ("report.json", "run.json", "evaluation.json", "transcript.json", "evidence")
    for item in required:
        if not (original / item).exists():
            return f"partially verifiable: missing original {item}"
    left, right = _record(original), _record(replayed)
    for part in left:
        if left[part] != right.get(part):
            return f"different {part}"
    original_grade = original / "grade.json"
    replayed_grade = replayed / "grade.json"
    if original_grade.exists() != replayed_grade.exists():
        return "partially verifiable: grade unavailable on one side"
    if original_grade.exists():
        before, after = read_json(original_grade), read_json(replayed_grade)
        for key, value in before.items():
            if after.get(key) != value:
                return f"different grade.{key}"
    return None
