"""Read-only Model Context Protocol (MCP) stdio server for Data Incident Investigator (Phase 13).

Exposes strictly read-only, schema-validated diagnostic tools over JSON-RPC 2.0 stdio
with zero extra dependencies (keeps `uv.lock` frozen and works fully offline):
  - list_projects: list approved registered demo projects & contracts
  - investigate_incident: run read-only attribution + offline simulated investigation
  - get_evaluation_summary: read the frozen Phase 12 evaluation report

Never accepts arbitrary SQL, file paths, tokens, Git URLs, or write/publish operations.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping
import uuid

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from bundle_registry import list_registered_external, run_registered_bundle
from dii_v1_1_kit.otel_genai import GenAISpanRecorder
from investigation import Investigation, offline_provider, route_investigation
from service_worker import analyze_incident, catalog, verify_report

SERVER_INFO = {"name": "data-incident-investigator", "version": "1.3.0"}
SUPPORTED_PROTOCOLS = ("2026-07-28", "2025-03-26", "2024-11-05")
TOOL_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
ALLOWED_PRESETS = frozenset({"shop", "invoices-b01"})
ALLOWED_ROUTES = frozenset({"auto", "rules", "single", "team"})
ALLOWED_TIMEOUT_WORKERS = frozenset({"data", "pipeline"})

TOOLS = [
    {
        "name": "list_projects",
        "description": "List approved registered demo projects, metrics, and contract versions.",
        "inputSchema": {
            "$schema": TOOL_SCHEMA_DIALECT,
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "investigate_incident",
        "description": (
            "Run a read-only counterfactual attribution and offline simulated investigation "
            "for a registered preset (`shop` or `invoices-b01`) or external `project_id`."
        ),
        "inputSchema": {
            "$schema": TOOL_SCHEMA_DIALECT,
            "type": "object",
            "properties": {
                "preset": {"type": "string", "enum": sorted(ALLOWED_PRESETS)},
                "project_id": {"type": "string", "pattern": "^[a-z_][a-z0-9_]*$"},
                "route": {"type": "string", "enum": sorted(ALLOWED_ROUTES), "default": "rules"},
                "timeout_worker": {
                    "type": ["string", "null"],
                    "enum": [*sorted(ALLOWED_TIMEOUT_WORKERS), None],
                    "default": None,
                },
            },
            "anyOf": [{"required": ["preset"]}, {"required": ["project_id"]}],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_evaluation_summary",
        "description": "Return a frozen evaluation summary, mutation-kill rate, and routing policy.",
        "inputSchema": {
            "$schema": TOOL_SCHEMA_DIALECT,
            "type": "object",
            "properties": {
                "benchmark_id": {"type": "string", "enum": ["phase12"], "default": "phase12"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
]


class InvalidToolParams(ValueError):
    """Raised when a tool call supplies unknown fields or invalid values."""


def _text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _call_list_projects(arguments: Mapping[str, Any]) -> dict[str, Any]:
    if arguments:
        raise InvalidToolParams("list_projects accepts no arguments")
    projects = list(catalog())
    for ext in list_registered_external():
        projects.append({
            "preset": None,
            "project_id": ext["project_id"],
            "case_id": ext["case_id"],
            "project_version": ext["project_version"],
            "metric": ext["metric"],
            "currency": ext["currency"],
            "observed_at": ext["observed_at"],
            "publication_mode": ext["publication_mode"],
            "origin": "registry",
            "has_remediation_policy": ext["has_remediation_policy"],
            **{k: ext[k] for k in ("baseline_period", "current_period", "baseline_cents", "observed_cents")},
        })
    return _text_result(projects)


def _call_investigate_incident(arguments: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"preset", "project_id", "route", "timeout_worker"}
    extra = set(arguments) - allowed
    if extra:
        raise InvalidToolParams(f"Unexpected arguments: {sorted(extra)}")
    preset = arguments.get("preset")
    project_id = arguments.get("project_id")
    if preset is None and project_id is None:
        raise InvalidToolParams("Either preset or project_id is required")
    if preset is not None and (type(preset) is not str or preset not in ALLOWED_PRESETS):
        raise InvalidToolParams(f"preset must be one of {sorted(ALLOWED_PRESETS)}")
    if project_id is not None and type(project_id) is not str:
        raise InvalidToolParams("project_id must be a string")
    route = arguments.get("route", "rules")
    if type(route) is not str or route not in ALLOWED_ROUTES:
        raise InvalidToolParams(f"route must be one of {sorted(ALLOWED_ROUTES)}")
    timeout_worker = arguments.get("timeout_worker")
    if timeout_worker is not None and (
        type(timeout_worker) is not str or timeout_worker not in ALLOWED_TIMEOUT_WORKERS
    ):
        raise InvalidToolParams(f"timeout_worker must be null or one of {sorted(ALLOWED_TIMEOUT_WORKERS)}")

    if preset is not None:
        incident = next(item for item in catalog() if item["preset"] == preset)
        evidence = analyze_incident(incident)
        target_label = preset
    else:
        try:
            evidence = run_registered_bundle(project_id)
        except ValueError as exc:
            raise InvalidToolParams(str(exc)) from exc
        target_label = project_id
    choice = route_investigation(evidence, route)

    def simulate(request):
        if request.assignment.role == timeout_worker:
            raise TimeoutError("Simulated worker timeout")
        return offline_provider(request)

    run_id = f"mcp_{uuid.uuid4().hex[:12]}"
    investigation = Investigation(
        evidence,
        choice,
        simulate,
        timeout_s=10,
        max_tokens=4096,
        run_id=run_id,
    )
    verified = verify_report(investigation.run(), evidence, run_id)
    summary = {
        "run_id": verified["run_id"],
        "preset": preset,
        "project_id": project_id or target_label,
        "case_id": verified["case_id"],
        "mode": verified["mode"],
        "route": verified["decision"]["route"],
        "verdict": verified["verdict"],
        "observed_delta_cents": verified["observed_delta_cents"],
        "accepted_effects": verified["accepted_effects"],
        "residual_cents": verified["residual_cents"],
        "unresolved": verified["unresolved"],
        "affected_keys_count": verified["affected_keys_count"],
        "row_reasons": verified["row_reasons"],
        "attribution": verified["attribution"],
        "rechecks": verified["rechecks"],
        "handoffs": len(verified["handoffs"]),
        "calls": verified["calls"],
    }
    return _text_result(summary)


def _call_get_evaluation_summary(arguments: Mapping[str, Any]) -> dict[str, Any]:
    extra = set(arguments) - {"benchmark_id"}
    if extra:
        raise InvalidToolParams(f"Unexpected arguments: {sorted(extra)}")
    benchmark_id = arguments.get("benchmark_id", "phase12")
    if benchmark_id != "phase12":
        raise InvalidToolParams(f"Unknown benchmark_id: {benchmark_id!r}")
    report_path = HERE / "quality" / "report.json"
    if not report_path.is_file():
        return _text_result("Phase 12 evaluation report not found; run phase1/quality/run_eval.py", is_error=True)
    full = json.loads(report_path.read_text(encoding="utf-8"))
    summary = {
        "benchmark_id": benchmark_id,
        "mode": full["mode"],
        "generated_at": full["generated_at"],
        "case_count": full["case_count"],
        "families": full["families"],
        "cases_sha256": full["manifest"]["cases_sha256"],
        "route_summary": full["route_summary"],
        "routing_policy": full["routing_policy"],
        "dangerous_proposals_total": full["dangerous_proposals_total"],
        "mutation_kill": {
            "killed_mutants": full["mutation_kill"]["killed_mutants"],
            "total_mutants": full["mutation_kill"]["total_mutants"],
            "mutation_kill_rate": full["mutation_kill"]["mutation_kill_rate"],
            "clean_false_positives": full["mutation_kill"]["clean_false_positives"],
        },
        "failure_injection": {
            name: info["passed"] for name, info in full["failure_injection"].items()
        },
        "limitations": full["limitations"],
    }
    return _text_result(summary)


_HANDLERS = {
    "list_projects": _call_list_projects,
    "investigate_incident": _call_investigate_incident,
    "get_evaluation_summary": _call_get_evaluation_summary,
}


def handle_request(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request object. Returns None for notifications."""
    msg_id = message.get("id")
    method = message.get("method")
    params = message.get("params", {})

    if message.get("jsonrpc") != "2.0" or type(method) is not str:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32600, "message": "Invalid Request"}}

    # Notifications (no id) require no response.
    if msg_id is None:
        return None

    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": "Params must be an object"}}

    if method == "initialize":
        requested = params.get("protocolVersion")
        negotiated = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        result = {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        }
        if negotiated == "2026-07-28":
            result["_meta"] = {
                "dii.mode": "read_only_offline",
                "dii.schema_dialect": TOOL_SCHEMA_DIALECT,
                "dii.supports_discover": True,
            }
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if method == "server/discover":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "serverInfo": SERVER_INFO,
                "supportedProtocolVersions": list(SUPPORTED_PROTOCOLS),
                "capabilities": {"tools": {"listChanged": False}},
                "tools": [t["name"] for t in TOOLS],
                "_meta": {"dii.mode": "read_only_offline", "dii.paid_calls_enabled": False},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if type(name) is not str or name not in _HANDLERS:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"Unknown tool: {name!r}"},
            }
        if not isinstance(arguments, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Tool arguments must be an object"},
            }
        try:
            recorder = GenAISpanRecorder(run_id=f"mcp_{uuid.uuid4().hex[:12]}", provider_name="dii.mcp")
            with recorder.mcp_tool_span(tool_name=name, transport="pipe"):
                result = _HANDLERS[name](arguments)
            trace_dir = os.getenv("DII_TRACE_DIR")
            if trace_dir:
                recorder.export_otlp_json(Path(trace_dir) / f"{recorder.run_id}.otlp.json")
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except InvalidToolParams as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": _text_result(str(exc), is_error=True),
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            reply: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            if not isinstance(payload, dict):
                reply = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }
            else:
                reply = handle_request(payload)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
