"""B4 tests: OpenTelemetry GenAI v0.1.0 unified traces, MCP spans, privacy redaction, and OTLP export."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import mcp_server
from dii_v1_1_kit.otel_genai import (
    CORE_SEMCONV_VERSION,
    GENAI_SEMCONV_VERSION,
    OTEL_SCHEMA_URL,
    GenAISpanRecorder,
    build_run_trace,
    export_run_trace_if_configured,
    sanitize_span_attributes,
    send_otlp_http,
    validate_genai_trace,
)


def _sample_run_and_events():
    run = {
        "id": "run_b4_001",
        "state": "complete",
        "created_at": "2027-01-01T19:00:00+00:00",
        "evidence_hash": "abcdef1234567890abcdef1234567890",
        "options": {"mode": "hybrid", "route": "team"},
        "report": {"mode": "hybrid", "model": "gpt-5.4-mini-2026-03-17", "verdict": "complete", "route": "team"},
    }
    events = [
        {"kind": "collecting", "created_at": "2027-01-01T19:00:00.100000+00:00", "payload": {"role": "verifier"}},
        {"kind": "routed", "created_at": "2027-01-01T19:00:00.200000+00:00", "payload": {"role": "router", "route": "team", "reason": "independent_discovery"}},
        {"kind": "llm_reserved", "created_at": "2027-01-01T19:00:00.300000+00:00", "payload": {"role": "data", "slot": "data-0"}},
        {
            "kind": "llm_completed",
            "created_at": "2027-01-01T19:00:01.100000+00:00",
            "payload": {"role": "data", "slot": "data-0", "input_tokens": 320, "output_tokens": 45, "cached_tokens": 12, "cost_micro_usd": 450},
        },
        {"kind": "evidence_handoff", "created_at": "2027-01-01T19:00:01.200000+00:00", "payload": {"role": "coordinator", "rows": 4}},
        {"kind": "verified", "created_at": "2027-01-01T19:00:01.300000+00:00", "payload": {"role": "verifier", "verdict": "complete"}},
        {"kind": "remediation_planned", "created_at": "2027-01-01T19:00:01.400000+00:00", "payload": {"role": "remediation", "change": "complete_composite_key"}},
        {"kind": "sql_replayed", "created_at": "2027-01-01T19:00:01.500000+00:00", "payload": {"role": "remediation", "rows": 4}},
        {"kind": "sandbox_check", "created_at": "2027-01-01T19:00:02.000000+00:00", "payload": {"role": "remediation", "stage": "green", "status": "pass"}},
    ]
    return run, events


class B4OtelTraceTests(unittest.TestCase):
    def test_unified_trace_conforms_to_genai_v01_and_core_v145(self):
        run, events = _sample_run_and_events()
        payload = build_run_trace(run, events)
        self.assertEqual(validate_genai_trace(payload), [])

        rs = payload["resourceSpans"][0]
        self.assertEqual(rs["schemaUrl"], OTEL_SCHEMA_URL)
        res_attrs = {a["key"]: next(iter(a["value"].values())) for a in rs["resource"]["attributes"]}
        self.assertEqual(res_attrs["service.name"], "data-incident-investigator")
        self.assertEqual(res_attrs["dii.semconv.genai.version"], GENAI_SEMCONV_VERSION)
        self.assertEqual(res_attrs["dii.semconv.core.version"], CORE_SEMCONV_VERSION)

        spans = rs["scopeSpans"][0]["spans"]
        trace_ids = {s["traceId"] for s in spans}
        self.assertEqual(len(trace_ids), 1)
        chat_span = next(s for s in spans if s["name"].startswith("chat "))
        chat_attrs = {a["key"]: next(iter(a["value"].values())) for a in chat_span["attributes"]}
        self.assertEqual(chat_attrs["gen_ai.provider.name"], "openai")
        self.assertEqual(chat_attrs["gen_ai.usage.input_tokens"], "320")
        self.assertEqual(chat_attrs["gen_ai.usage.output_tokens"], "45")
        self.assertEqual(chat_attrs["dii.cost.micro_usd"], "450")
        # Duration reflects llm_reserved -> llm_completed (~800ms).
        dur_ms = (int(chat_span["endTimeUnixNano"]) - int(chat_span["startTimeUnixNano"])) / 1_000_000
        self.assertAlmostEqual(dur_ms, 800.0, delta=5.0)
        # Handoff, verifier, and sandbox spans live inside the same trace.
        names = {s["name"] for s in spans}
        self.assertTrue({"invoke_agent dii_coordinator", "execute_tool evidence_handoff", "invoke_agent verified", "execute_tool sandbox_check"} <= names)

    def test_validator_rejects_missing_usage_raw_prompts_and_secrets(self):
        run, events = _sample_run_and_events()
        payload = build_run_trace(run, events)
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        chat_span = next(s for s in spans if s["name"].startswith("chat "))
        chat_span["attributes"] = [a for a in chat_span["attributes"] if a["key"] != "gen_ai.usage.input_tokens"]
        chat_span["attributes"].append({"key": "gen_ai.prompt", "value": {"stringValue": "raw customer prompt"}})
        chat_span["attributes"].append({"key": "dii.note", "value": {"stringValue": "sk-testsecretkey1234567890"}})
        chat_span["parentSpanId"] = "0000000000000000"
        errs = validate_genai_trace(payload)
        self.assertTrue(any("gen_ai.usage.input_tokens" in e for e in errs), errs)
        self.assertTrue(any("forbidden attribute key: gen_ai.prompt" in e for e in errs), errs)
        self.assertTrue(any("secret leaked in attribute: dii.note" in e for e in errs), errs)
        self.assertTrue(any("dangling parentSpanId" in e for e in errs), errs)

    def test_sanitizer_strips_forbidden_keys_and_redacts_secrets(self):
        clean = sanitize_span_attributes({
            "gen_ai.usage.input_tokens": 100,
            "gen_ai.usage.output_tokens": 20,
            "gen_ai.prompt": "do not store",
            "messages": "do not store",
            "dii.api_key": "sk-1234567890abcdef",
            "dii.raw_rows": "secret customer data",
            "dii.status": "ok Bearer abcdef1234567890",
        })
        self.assertEqual(clean, {
            "gen_ai.usage.input_tokens": 100,
            "gen_ai.usage.output_tokens": 20,
            "dii.status": "ok [REDACTED]",
        })

    def test_local_json_and_loopback_otlp_export_and_mcp_span(self):
        run, events = _sample_run_and_events()
        received = []

        class Collector(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, json.loads(body)))
                self.send_response(200)
                self.end_headers()

        with tempfile.TemporaryDirectory() as tmp:
            trace_dir = Path(tmp)
            with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as srv:
                t = Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    endpoint = f"http://127.0.0.1:{srv.server_port}"
                    with patch.dict(os.environ, {"DII_TRACE_DIR": str(trace_dir), "DII_OTLP_ENDPOINT": endpoint}):
                        out = export_run_trace_if_configured(run, events)
                    self.assertTrue(out is not None and out.is_file())
                    saved = json.loads(out.read_text(encoding="utf-8"))
                    self.assertEqual(validate_genai_trace(saved), [])
                    self.assertEqual(len(received), 1)
                    self.assertEqual(received[0][0], "/v1/traces")
                    self.assertEqual(validate_genai_trace(received[0][1]), [])

                    # Direct send_otlp_http works identically.
                    self.assertEqual(send_otlp_http(endpoint + "/v1/traces", saved), 200)
                    self.assertEqual(len(received), 2)
                finally:
                    srv.shutdown()
                    t.join(timeout=5)

            # MCP tools/call writes an OTel GenAI execute_tool span without raw payloads.
            mcp_dir = trace_dir / "mcp"
            with patch.dict(os.environ, {"DII_TRACE_DIR": str(mcp_dir)}):
                reply = mcp_server.handle_request({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "list_projects", "arguments": {}},
                })
            self.assertFalse(reply["result"]["isError"])
            files = list(mcp_dir.glob("*.otlp.json"))
            self.assertEqual(len(files), 1)
            mcp_trace = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(validate_genai_trace(mcp_trace), [])
            attrs = {a["key"]: next(iter(a["value"].values())) for a in mcp_trace["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]}
            self.assertEqual(attrs["mcp.method.name"], "tools/call")
            self.assertEqual(attrs["gen_ai.tool.name"], "list_projects")
            self.assertEqual(attrs["network.transport"], "pipe")


if __name__ == "__main__":
    unittest.main()
