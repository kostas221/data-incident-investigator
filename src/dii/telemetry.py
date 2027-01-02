"""OpenTelemetry GenAI semantic conventions (open-telemetry/semantic-conventions-genai).

Zero-overhead no-op when no TracerProvider/MeterProvider is registered by the host process.
Configure an OTLP exporter (e.g. Grafana Tempo, Langfuse, Honeycomb, Datadog) in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics as otel_metrics, trace
from opentelemetry.trace import Span, StatusCode

TRACER_NAME = "dii.investigator"
METER_NAME = "dii.investigator"


def get_tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


def get_meter() -> otel_metrics.Meter:
    return otel_metrics.get_meter(METER_NAME)


def record_llm_turn(
    span: Span | None,
    turn: Any,
    *,
    duration_s: float | None = None,
    provider: str = "",
) -> None:
    """Record per-turn LLM token usage and latency on OTel metrics + active span (no-op if unconfigured)."""
    usage = getattr(turn, "usage", None) or {}
    model = str(getattr(turn, "model", "") or "")
    attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model}
    if provider:
        attrs["gen_ai.provider.name"] = provider
    in_tok = int(usage.get("input", 0) or 0)
    out_tok = int(usage.get("output", 0) or 0)
    meter = get_meter()
    token_hist = meter.create_histogram(
        "gen_ai.client.token.usage",
        unit="{token}",
        description="Measures number of input and output tokens used per LLM call.",
    )
    if in_tok:
        token_hist.record(in_tok, {**attrs, "gen_ai.token.type": "input"})
    if out_tok:
        token_hist.record(out_tok, {**attrs, "gen_ai.token.type": "output"})
    if duration_s is not None and duration_s >= 0:
        dur_hist = meter.create_histogram(
            "gen_ai.client.operation.duration",
            unit="s",
            description="GenAI LLM client operation duration.",
        )
        dur_hist.record(float(duration_s), attrs)
    if span is not None and span.is_recording():
        span.add_event(
            "gen_ai.llm.turn",
            {
                "gen_ai.request.model": model,
                "gen_ai.usage.input_tokens": in_tok,
                "gen_ai.usage.output_tokens": out_tok,
                "gen_ai.response.finish_reason": str(getattr(turn, "stop", "")),
                **({"gen_ai.client.operation.duration_s": round(float(duration_s), 4)} if duration_s is not None else {}),
            },
        )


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
