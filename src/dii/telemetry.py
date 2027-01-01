"""OpenTelemetry GenAI semantic conventions (open-telemetry/semantic-conventions-genai).

Zero-overhead no-op when no TracerProvider/MeterProvider is registered by the host process.
Configure an OTLP exporter (e.g. Grafana Tempo, Langfuse, Honeycomb, Datadog) in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, StatusCode

TRACER_NAME = "dii.investigator"


def get_tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


@contextmanager
def span_agent(name: str, *, case_id: str, arch: str, model: str = "", provider: str = "") -> Iterator[Span]:
    """Emit a `gen_ai.invoke_agent` span carrying standardized GenAI + DII attributes."""
    tracer = get_tracer()
    with tracer.start_as_current_span(f"gen_ai.invoke_agent {name}") as span:
        span.set_attribute("gen_ai.operation.name", "invoke_agent")
        span.set_attribute("gen_ai.agent.name", name)
        if provider:
            span.set_attribute("gen_ai.provider.name", provider)
        if model:
            span.set_attribute("gen_ai.request.model", model)
        span.set_attribute("dii.case_id", case_id)
        span.set_attribute("dii.arch", arch)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(StatusCode.ERROR, str(exc))
            raise


@contextmanager
def span_tool(tool_name: str, *, case_id: str = "", call_id: str = "") -> Iterator[Span]:
    """Emit a `gen_ai.execute_tool` span for any local or MCP tool execution."""
    tracer = get_tracer()
    with tracer.start_as_current_span(f"gen_ai.execute_tool {tool_name}") as span:
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", tool_name)
        if call_id:
            span.set_attribute("gen_ai.tool.call.id", call_id)
        if case_id:
            span.set_attribute("dii.case_id", case_id)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(StatusCode.ERROR, str(exc))
            raise


def record_evaluation(span: Span, evaluation: Any, usage: dict | None = None) -> None:
    """Attach deterministic evaluation outcomes and token/cost usage to a span."""
    span.set_attribute("dii.evaluation.status", evaluation.status)
    span.set_attribute("dii.explained_cents", int(evaluation.explained_cents))
    span.set_attribute("dii.unexplained_cents", int(evaluation.unexplained_cents))
    span.set_attribute("dii.accepted_claims", len(evaluation.accepted))
    span.set_attribute("dii.rejected_claims", len(evaluation.verdicts) - len(evaluation.accepted))
    if usage:
        span.set_attribute("gen_ai.usage.input_tokens", int(usage.get("input_tokens", 0)))
        span.set_attribute("gen_ai.usage.output_tokens", int(usage.get("output_tokens", 0)))
        span.set_attribute("dii.cost_usd", float(usage.get("cost_usd", 0.0)))


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    if ctx and ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return None
