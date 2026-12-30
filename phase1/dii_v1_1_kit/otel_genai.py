"""OpenTelemetry GenAI multi-agent span recorder (2026 semantic conventions).

Emits lightweight, dependency-free JSONL spans conforming to the 2026 OpenTelemetry
GenAI agentic taxonomy (`gen_ai.agent.*`, `gen_ai.task.*`, `gen_ai.team.*`, `mcp.*`)
so DII runs can be inspected in Phoenix, LangSmith, Jaeger, or OTel Weaver alongside
the PostgreSQL SSE event stream.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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
            "attributes": self.attributes,
        }


class GenAISpanRecorder:
    """Collects OTel GenAI spans for a single investigation run."""

    def __init__(self, *, run_id: str, team_name: str = "dii_investigator_team") -> None:
        self.run_id = run_id
        self.team_name = team_name
        self.trace_id = uuid.uuid4().hex
        self._spans: list[GenAISpan] = []

    @contextmanager
    def agent_span(
        self,
        *,
        agent_name: str,
        operation: str,
        task_hypothesis: str | None = None,
        parent_span_id: str | None = None,
        extra_attributes: dict[str, Any] | None = None,
    ) -> Iterator[GenAISpan]:
        attrs: dict[str, Any] = {
            "dii.run_id": self.run_id,
            "gen_ai.team.name": self.team_name,
            "gen_ai.agent.name": agent_name,
            "gen_ai.operation.name": operation,
        }
        if task_hypothesis is not None:
            attrs["gen_ai.task.description"] = task_hypothesis
        if extra_attributes:
            attrs.update(extra_attributes)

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
            span.end_unix_nano = time.time_ns()
            self._spans.append(span)

    def spans(self) -> tuple[GenAISpan, ...]:
        return tuple(self._spans)

    def export_jsonl(self, path: Path) -> None:
        payload = "\n".join(json.dumps(s.to_dict(), ensure_ascii=False) for s in self._spans)
        path.write_text(payload + ("\n" if payload else ""), encoding="utf-8")

    def otlp_payload(self) -> dict:
        """Return the OTLP/HTTP JSON representation of this run's completed spans."""
        spans = []
        for span in self._spans:
            record = {
                "traceId": span.trace_id,
                "spanId": span.span_id,
                "name": span.name,
                "kind": 1,
                "startTimeUnixNano": str(span.start_unix_nano),
                "endTimeUnixNano": str(span.end_unix_nano),
                "attributes": [_otlp_attribute(k, v) for k, v in span.attributes.items()],
                "status": {"code": 2 if span.status == "ERROR" else 1},
            }
            if span.parent_span_id:
                record["parentSpanId"] = span.parent_span_id
            spans.append(record)
        return {"resourceSpans": [{
            "resource": {"attributes": [_otlp_attribute("service.name", "data-incident-investigator")]},
            "scopeSpans": [{"scope": {"name": "dii.investigation"}, "spans": spans}],
        }]}


def _otlp_attribute(key: str, value: str | bool | float) -> dict:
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
