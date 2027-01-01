"""OpenTelemetry GenAI multi-agent span recorder (GenAI v0.1.0 / core v1.45.0).

Emits lightweight, dependency-free JSONL and OTLP/HTTP JSON traces conforming to
OpenTelemetry GenAI semantic conventions v0.1.0 (`gen_ai.provider.name`,
`gen_ai.operation.name`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`,
`gen_ai.agent.name`, `gen_ai.tool.name`, `mcp.method.name`) with strict redaction so
raw prompts, customer rows, and credentials can never enter a trace.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

GENAI_SEMCONV_VERSION = "0.1.0"
CORE_SEMCONV_VERSION = "1.45.0"
OTEL_SCHEMA_URL = f"https://opentelemetry.io/schemas/{CORE_SEMCONV_VERSION}"

_SECRET_RE = re.compile(
    r"(?i)(?:sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{16,}|bearer\s+[a-z0-9._-]{12,})"
)
_FORBIDDEN_ATTR_TOKENS = (
    "prompt",
    "raw_rows",
    "customer",
    "authorization",
    "api_key",
    "password",
    "cookie",
    "secret",
)


def _is_forbidden_key(key: str) -> bool:
    low = key.lower()
    if low.endswith(("_tokens", ".tokens")) and low.startswith("gen_ai.usage."):
        return False
    if low in {"messages", "gen_ai.input.messages", "gen_ai.output.messages", "dii.raw_sql_rows"}:
        return True
    return any(tok in low for tok in _FORBIDDEN_ATTR_TOKENS)


def sanitize_span_attributes(attrs: Mapping[str, Any]) -> dict[str, Any]:
    """Drop raw-content/credential keys and redact secret-shaped string values."""
    clean: dict[str, Any] = {}
    for k, v in attrs.items():
        if _is_forbidden_key(k):
            continue
        if isinstance(v, str):
            clean[k] = _SECRET_RE.sub("[REDACTED]", v)
        elif isinstance(v, (bool, int, float)):
            clean[k] = v
    return clean


def _hex_id(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def _parse_ns(ts: Any, fallback_ns: int) -> int:
    if isinstance(ts, int):
        return ts
    if isinstance(ts, float):
        return int(ts * 1_000_000_000)
    if isinstance(ts, str) and ts:
        try:
            iso = ts.replace("Z", "+00:00")
            return int(datetime.fromisoformat(iso).timestamp() * 1_000_000_000)
        except ValueError:
            return fallback_ns
    return fallback_ns


@dataclass
class GenAISpan:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    start_unix_nano: int
    end_unix_nano: int = 0
    status: str = "OK"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "start_unix_nano": self.start_unix_nano,
            "end_unix_nano": self.end_unix_nano,
            "duration_ms": round((self.end_unix_nano - self.start_unix_nano) / 1_000_000, 3),
            "status": self.status,
            "attributes": sanitize_span_attributes(self.attributes),
        }


class GenAISpanRecorder:
    """Collects OTel GenAI v0.1.0 spans for a single investigation or MCP call."""

    def __init__(
        self,
        *,
        run_id: str,
        team_name: str = "dii_investigator_team",
        provider_name: str = "dii.local",
        trace_id: str | None = None,
    ) -> None:
        self.run_id = run_id
        self.team_name = team_name
        self.provider_name = provider_name
        self.trace_id = trace_id or _hex_id(f"dii-trace:{run_id}", 32)
        self._spans: list[GenAISpan] = []

    @contextmanager
    def agent_span(
        self,
        *,
        agent_name: str,
        operation: str,
        task_hypothesis: str | None = None,
        parent_span_id: str | None = None,
        provider_name: str | None = None,
        extra_attributes: dict[str, Any] | None = None,
    ) -> Iterator[GenAISpan]:
        attrs: dict[str, Any] = {
            "dii.run_id": self.run_id,
            "gen_ai.provider.name": provider_name or self.provider_name,
            "gen_ai.team.name": self.team_name,
            "gen_ai.agent.name": agent_name,
            "gen_ai.operation.name": operation,
        }
        if task_hypothesis is not None:
            attrs["gen_ai.task.description"] = task_hypothesis
        if extra_attributes:
            attrs.update(sanitize_span_attributes(extra_attributes))

        span = GenAISpan(
            trace_id=self.trace_id,
            span_id=uuid.uuid4().hex[:16],
            parent_span_id=parent_span_id,
            name=f"{operation} {agent_name}",
            start_unix_nano=time.time_ns(),
            attributes=attrs,
        )
        try:
            yield span
        except Exception as exc:
            span.status = "ERROR"
            span.attributes["error.type"] = type(exc).__name__
            raise
        finally:
            span.attributes = sanitize_span_attributes(span.attributes)
            span.end_unix_nano = time.time_ns()
            self._spans.append(span)

    @contextmanager
    def mcp_tool_span(
        self,
        *,
        tool_name: str,
        transport: str = "pipe",
        parent_span_id: str | None = None,
        extra_attributes: dict[str, Any] | None = None,
    ) -> Iterator[GenAISpan]:
        """Record an MCP tool call span with zero raw request/response payloads."""
        attrs: dict[str, Any] = {
            "dii.run_id": self.run_id,
            "gen_ai.provider.name": "dii.mcp",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool_name,
            "mcp.method.name": "tools/call",
            "network.transport": transport,
        }
        if extra_attributes:
            attrs.update(sanitize_span_attributes(extra_attributes))
        span = GenAISpan(
            trace_id=self.trace_id,
            span_id=uuid.uuid4().hex[:16],
            parent_span_id=parent_span_id,
            name=f"execute_tool {tool_name}",
            start_unix_nano=time.time_ns(),
            attributes=attrs,
        )
        try:
            yield span
        except Exception as exc:
            span.status = "ERROR"
            span.attributes["error.type"] = type(exc).__name__
            raise
        finally:
            span.attributes = sanitize_span_attributes(span.attributes)
            span.end_unix_nano = time.time_ns()
            self._spans.append(span)

    def spans(self) -> tuple[GenAISpan, ...]:
        return tuple(self._spans)

    def export_jsonl(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = "\n".join(json.dumps(s.to_dict(), ensure_ascii=False) for s in self._spans)
        path.write_text(payload + ("\n" if payload else ""), encoding="utf-8")

    def otlp_payload(self) -> dict[str, Any]:
        """Return the OTLP/HTTP JSON representation of this run's completed spans."""
        spans = []
        for span in self._spans:
            clean_attrs = sanitize_span_attributes(span.attributes)
            record: dict[str, Any] = {
                "traceId": span.trace_id,
                "spanId": span.span_id,
                "name": span.name,
                "kind": 1,
                "startTimeUnixNano": str(span.start_unix_nano),
                "endTimeUnixNano": str(max(span.end_unix_nano, span.start_unix_nano)),
                "attributes": [_otlp_attribute(k, v) for k, v in clean_attrs.items()],
                "status": {"code": 2 if span.status == "ERROR" else 1},
            }
            if span.parent_span_id:
                record["parentSpanId"] = span.parent_span_id
            spans.append(record)
        return {
            "resourceSpans": [{
                "schemaUrl": OTEL_SCHEMA_URL,
                "resource": {
                    "attributes": [
                        _otlp_attribute("service.name", "data-incident-investigator"),
                        _otlp_attribute("dii.semconv.genai.version", GENAI_SEMCONV_VERSION),
                        _otlp_attribute("dii.semconv.core.version", CORE_SEMCONV_VERSION),
                    ]
                },
                "scopeSpans": [{
                    "scope": {"name": "dii.investigation", "version": "1.3.0"},
                    "schemaUrl": OTEL_SCHEMA_URL,
                    "spans": spans,
                }],
            }]
        }

    def export_otlp_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.otlp_payload(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_run_trace(run: Mapping[str, Any], events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Convert a durable DII run + event stream into one unified OTel GenAI v0.1.0 trace."""
    rid = str(run["id"])
    trace_id = _hex_id(f"dii-trace:{rid}", 32)
    root_span_id = _hex_id(f"dii-root:{rid}", 16)
    base_ns = _parse_ns(run.get("created_at"), time.time_ns())
    report = run.get("report") or {}
    options = run.get("options") or {}
    mode = str(report.get("mode") or options.get("mode") or "offline")
    provider_name = "openai" if mode == "hybrid" else "dii.local"
    route = str(
        (report.get("decision") or {}).get("route")
        or report.get("route")
        or options.get("route")
        or "auto"
    )
    verdict = str(report.get("verdict") or run.get("state") or "unknown")

    child_spans: list[GenAISpan] = []
    reserved_start: dict[str, int] = {}
    first_ns = base_ns
    last_ns = base_ns

    for idx, ev in enumerate(events):
        kind = str(ev.get("kind", ""))
        payload = ev.get("payload") or {}
        ts_ns = _parse_ns(ev.get("created_at") or ev.get("at"), base_ns + idx * 1_000_000)
        first_ns = min(first_ns, ts_ns)
        last_ns = max(last_ns, ts_ns)
        sid = _hex_id(f"dii-ev:{rid}:{idx}:{kind}", 16)

        if kind == "llm_reserved":
            slot = str(payload.get("slot") or idx)
            reserved_start[slot] = ts_ns
            continue

        if kind == "llm_completed":
            slot = str(payload.get("slot") or idx)
            start_ns = reserved_start.get(slot, ts_ns)
            model = str(report.get("model") or payload.get("model") or "unknown")
            child_spans.append(GenAISpan(
                trace_id=trace_id,
                span_id=sid,
                parent_span_id=root_span_id,
                name=f"chat {model}",
                start_unix_nano=start_ns,
                end_unix_nano=max(ts_ns, start_ns),
                status="OK",
                attributes=sanitize_span_attributes({
                    "dii.run_id": rid,
                    "dii.slot": slot,
                    "dii.request.status": "confirmed",
                    "gen_ai.provider.name": provider_name,
                    "gen_ai.operation.name": "chat",
                    "gen_ai.agent.name": str(payload.get("role") or "agent"),
                    "gen_ai.request.model": model,
                    "gen_ai.usage.input_tokens": int(payload.get("input_tokens", 0)),
                    "gen_ai.usage.output_tokens": int(payload.get("output_tokens", 0)),
                    "gen_ai.usage.cached_tokens": int(payload.get("cached_tokens", 0)),
                    "dii.cost.micro_usd": int(payload.get("cost_micro_usd", 0)),
                }),
            ))
            continue

        if kind == "llm_unconfirmed":
            slot = str(payload.get("slot") or idx)
            start_ns = reserved_start.get(slot, ts_ns)
            child_spans.append(GenAISpan(
                trace_id=trace_id,
                span_id=sid,
                parent_span_id=root_span_id,
                name="chat unconfirmed",
                start_unix_nano=start_ns,
                end_unix_nano=max(ts_ns, start_ns),
                status="ERROR",
                attributes=sanitize_span_attributes({
                    "dii.run_id": rid,
                    "dii.slot": slot,
                    "dii.request.status": str(payload.get("reason") or "unconfirmed"),
                    "gen_ai.provider.name": provider_name,
                    "gen_ai.operation.name": "chat",
                    "gen_ai.agent.name": str(payload.get("role") or "agent"),
                    "gen_ai.usage.input_tokens": 0,
                    "gen_ai.usage.output_tokens": 0,
                }),
            ))
            continue

        if kind in {"evidence_handoff", "remediation_planned", "sql_replayed", "sandbox_check", "verified", "routed", "collecting"}:
            op = "execute_tool" if kind in {"evidence_handoff", "sql_replayed", "sandbox_check"} else "invoke_agent"
            attrs: dict[str, Any] = {
                "dii.run_id": rid,
                "dii.event.kind": kind,
                "gen_ai.provider.name": "dii.local",
                "gen_ai.operation.name": op,
                "gen_ai.agent.name": str(payload.get("role") or "coordinator"),
            }
            if op == "execute_tool":
                attrs["gen_ai.tool.name"] = kind
            for key in ("route", "reason", "verdict", "stage", "status", "rows", "change"):
                if key in payload and isinstance(payload[key], (str, int, float, bool)):
                    attrs[f"dii.{key}"] = payload[key]
            if "evidence_hash" in run and isinstance(run["evidence_hash"], str):
                attrs["dii.evidence.id"] = run["evidence_hash"][:16]
            child_spans.append(GenAISpan(
                trace_id=trace_id,
                span_id=sid,
                parent_span_id=root_span_id,
                name=f"{op} {kind}",
                start_unix_nano=ts_ns,
                end_unix_nano=ts_ns,
                status="ERROR" if kind == "sandbox_check" and payload.get("status") == "error" else "OK",
                attributes=sanitize_span_attributes(attrs),
            ))

    root_status = "ERROR" if run.get("state") == "failed" else "OK"
    root_attrs: dict[str, Any] = {
        "dii.run_id": rid,
        "dii.route": route,
        "dii.mode": mode,
        "dii.verdict": verdict,
        "gen_ai.provider.name": provider_name,
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "dii_coordinator",
        "gen_ai.team.name": "dii_investigator_team",
    }
    if isinstance(run.get("error"), str) and run["error"]:
        root_attrs["error.type"] = run["error"]
    if isinstance(run.get("evidence_hash"), str):
        root_attrs["dii.evidence.id"] = run["evidence_hash"][:16]

    recorder = GenAISpanRecorder(run_id=rid, provider_name=provider_name, trace_id=trace_id)
    recorder._spans = [
        GenAISpan(
            trace_id=trace_id,
            span_id=root_span_id,
            parent_span_id=None,
            name="invoke_agent dii_coordinator",
            start_unix_nano=first_ns,
            end_unix_nano=max(last_ns, first_ns),
            status=root_status,
            attributes=sanitize_span_attributes(root_attrs),
        ),
        *child_spans,
    ]
    return recorder.otlp_payload()


def validate_genai_trace(payload: Mapping[str, Any]) -> list[str]:
    """Validate an OTLP JSON trace against DII's GenAI v0.1.0 & privacy invariants."""
    errors: list[str] = []
    resource_spans = payload.get("resourceSpans")
    if not isinstance(resource_spans, list) or not resource_spans:
        return ["missing resourceSpans"]
    all_span_ids: set[str] = set()
    all_spans: list[Mapping[str, Any]] = []
    for rs in resource_spans:
        if rs.get("schemaUrl") != OTEL_SCHEMA_URL:
            errors.append(f"unexpected schemaUrl: {rs.get('schemaUrl')!r}")
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                sid = str(span.get("spanId", ""))
                tid = str(span.get("traceId", ""))
                if not re.fullmatch(r"[0-9a-f]{32}", tid):
                    errors.append(f"invalid traceId: {tid!r}")
                if not re.fullmatch(r"[0-9a-f]{16}", sid):
                    errors.append(f"invalid spanId: {sid!r}")
                all_span_ids.add(sid)
                all_spans.append(span)

    for span in all_spans:
        parent = span.get("parentSpanId")
        if parent and parent not in all_span_ids:
            errors.append(f"dangling parentSpanId: {parent!r}")
        start = int(span.get("startTimeUnixNano", "0"))
        end = int(span.get("endTimeUnixNano", "0"))
        if end < start:
            errors.append(f"negative duration on span {span.get('name')}")
        attrs: dict[str, Any] = {}
        for item in span.get("attributes", []):
            key = str(item.get("key", ""))
            if _is_forbidden_key(key):
                errors.append(f"forbidden attribute key: {key}")
            val_obj = item.get("value", {})
            val = next(iter(val_obj.values()), None) if isinstance(val_obj, Mapping) else None
            if isinstance(val, str) and _SECRET_RE.search(val):
                errors.append(f"secret leaked in attribute: {key}")
            attrs[key] = val
        if "gen_ai.provider.name" not in attrs:
            errors.append(f"missing gen_ai.provider.name on {span.get('name')}")
        op = attrs.get("gen_ai.operation.name")
        if op not in {"invoke_agent", "execute_tool", "chat"}:
            errors.append(f"unsupported gen_ai.operation.name: {op!r}")
        if op == "chat":
            for req_key in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"):
                if req_key not in attrs:
                    errors.append(f"missing {req_key} on chat span {span.get('name')}")
    return errors


def send_otlp_http(endpoint: str, payload: Mapping[str, Any], *, timeout: float = 3.0) -> int:
    """POST OTLP/HTTP JSON to an explicitly configured collector URL."""
    url = endpoint.rstrip("/")
    if not url.endswith("/v1/traces"):
        url += "/v1/traces"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - explicit operator endpoint
        return int(resp.status)


def export_run_trace_if_configured(run: Mapping[str, Any], events: Sequence[Mapping[str, Any]]) -> Path | None:
    """Write local OTLP JSON when DII_TRACE_DIR is set and optionally POST to DII_OTLP_ENDPOINT."""
    trace_dir = os.getenv("DII_TRACE_DIR")
    otlp_endpoint = os.getenv("DII_OTLP_ENDPOINT")
    if not trace_dir and not otlp_endpoint:
        return None
    payload = build_run_trace(run, events)
    out_path: Path | None = None
    if trace_dir:
        out_path = Path(trace_dir) / f"{run['id']}.otlp.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if otlp_endpoint:
        send_otlp_http(otlp_endpoint, payload)
    return out_path


def _otlp_attribute(key: str, value: str | bool | float) -> dict[str, Any]:
    if isinstance(value, bool):
        typed = {"boolValue": value}
    elif isinstance(value, int):
        typed = {"intValue": str(value)}
    elif isinstance(value, float):
        typed = {"doubleValue": value}
    elif isinstance(value, str):
        typed = {"stringValue": value}
    else:
        raise TypeError(f"Unsupported OTLP attribute type for {key}")
    return {"key": key, "value": typed}
