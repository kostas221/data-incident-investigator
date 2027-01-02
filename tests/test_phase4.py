"""Phase 4 production platform tests: adapters, lineage, telemetry, routing, durable, MCP, ASGI service."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path

import httpx
import pytest

from dii.adapters import DuckDBAdapter, IncidentConfig, MetricContract, PostgresAdapter, dbt_v2_column_lineage, default_config, load_incident_config
from dii.baseline import investigate_case
from dii.claims import evaluate
from dii.durable import idempotency_key, open_checkpointer
from dii.mcp_server import MCP_PROTOCOL_VERSION, MCPAuthConfig, create_mcp_asgi, make_static_token_verifier
from dii.routing import route_evaluation
from dii.service import create_app
from dii.telemetry import record_evaluation, span_agent, span_tool

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"


def test_incident_config_roundtrip_and_metric_contract(tmp_path):
    cfg = default_config()
    cfg_path = tmp_path / "incident.json"
    cfg_path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    loaded = load_incident_config(cfg_path)
    assert isinstance(loaded, IncidentConfig)
    assert loaded.stage_map()["fct_daily_revenue"] == ("main.fct_daily_revenue", "net_revenue_cents")
    assert loaded.join_map()["int_orders_with_store"]["keys"] == ["store_id", "store_code"]

    contract_path = tmp_path / "metric.yml"
    contract_path.write_text(
        "name: daily_net_revenue\ncurrency: EUR\ntimezone: Europe/Athens\ngrain: day\n", encoding="utf-8"
    )
    mc = MetricContract.from_yaml(contract_path)
    assert mc.name == "daily_net_revenue" and mc.currency == "EUR"


def test_duckdb_adapter_readonly_and_dbt_v2_lineage(tmp_path):
    with DuckDBAdapter(DEMO / "case_004" / "snapshot.duckdb") as db:
        cols, rows = db.query("select count(*) as n from main.fct_daily_revenue")
        assert cols == ["n"] and rows == [(2,)]
    info = dbt_v2_column_lineage(DEMO / "case_004" / "artifacts" / "manifest.json", "int_orders_with_store")
    assert info["unique_id"] == "model.dii.int_orders_with_store"
    assert info["dbt_version"] is None  # minimal demo manifest omits metadata
    assert "model.dii.stg_orders" in info["parents"]
    assert "model.dii.fct_daily_revenue" in info["children"]

    full_manifest = tmp_path / "manifest.json"
    full_manifest.write_text(json.dumps({
        "metadata": {"dbt_version": "2.0.13"},
        "nodes": {"model.dii.int_orders_with_store": {
            "name": "int_orders_with_store",
            "relation_name": '"main"."int_orders_with_store"',
            "config": {"materialized": "table", "static_analysis": "on"},
            "columns": {"net_cents": {"data_type": "bigint", "lineage": ["model.dii.stg_orders.net_cents"]}},
            "checksum": {"checksum": "abc"},
        }},
        "parent_map": {"model.dii.int_orders_with_store": ["model.dii.stg_orders"]},
        "child_map": {"model.dii.int_orders_with_store": ["model.dii.fct_daily_revenue"]},
    }), encoding="utf-8")
    full_info = dbt_v2_column_lineage(full_manifest, "int_orders_with_store")
    assert full_info["dbt_version"] == "2.0.13"
    assert full_info["static_analysis_mode"] == "on"
    assert full_info["columns"]["net_cents"]["lineage"] == ["model.dii.stg_orders.net_cents"]


def test_postgres_adapter_explains_missing_optional_extra(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "psycopg", None)
    with pytest.raises(RuntimeError, match="extra postgres"):
        PostgresAdapter("postgresql://localhost/nonexistent")


def test_routing_maps_accepted_claims_only():
    report, evidence, case, sha = investigate_case(DEMO / "case_004")
    ev = evaluate(report, evidence, case, sha)
    routed = route_evaluation(ev, case["alert"])
    assert routed["status"] == "fully_explained"
    owners = {(n["claim_type"], n["owner_team"]) for n in routed["notifications"]}
    assert owners == {
        ("source_change", "business_owner"),
        ("pipeline_join_change", "analytics_engineering"),
    }


def test_telemetry_spans_are_safe_noops_without_sdk():
    report, evidence, case, sha = investigate_case(DEMO / "case_004")
    ev = evaluate(report, evidence, case, sha)
    with span_agent("baseline", case_id="case_004", arch="baseline") as sp:
        with span_tool("check_source_totals", case_id="case_004", call_id="c1"):
            pass
        record_evaluation(sp, ev, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})


def test_durable_helpers():
    k1 = idempotency_key("t1", "case_004", "abc", "notify")
    k2 = idempotency_key("t1", "case_004", "abc", "notify")
    k3 = idempotency_key("t2", "case_004", "abc", "notify")
    assert k1 == k2 and k1 != k3 and k1.startswith("idem_")

    async def check():
        async with open_checkpointer() as saver:
            return type(saver).__name__

    assert asyncio.run(check()) == "InMemorySaver"


def test_mcp_server_streamable_http_and_security():
    resource = "https://dii.internal/mcp"
    auth = MCPAuthConfig(
        resource_uri=resource,
        authorization_servers=["https://auth.internal"],
        allowed_origins={"https://client.internal"},
        token_verifier=make_static_token_verifier("good-token", resource_uri=resource, scope="dii:read"),
        required_scope="dii:read",
    )
    app = create_mcp_asgi(DEMO, auth)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://dii.internal") as client:
            # RFC 9728 metadata
            meta = await client.get("/.well-known/oauth-protected-resource")
            assert meta.status_code == 200
            assert meta.json()["resource"] == resource

            # DNS rebinding Origin protection
            bad_origin = await client.post("/mcp", headers={"Origin": "https://evil.example"},
                                           json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert bad_origin.status_code == 403

            # Missing bearer token -> 401 with WWW-Authenticate resource_metadata
            unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert unauth.status_code == 401
            assert "resource_metadata=" in unauth.headers["www-authenticate"]

            headers = {
                "Authorization": "Bearer good-token",
                "Origin": "https://client.internal",
                "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
            }
            init = await client.post("/mcp", headers={**headers, "Mcp-Method": "initialize"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": MCP_PROTOCOL_VERSION},
            })
            assert init.status_code == 200
            assert init.json()["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION

            tools = await client.post("/mcp", headers={**headers, "Mcp-Method": "tools/list"},
                                      json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {t["name"] for t in tools.json()["result"]["tools"]}
            assert {"compare_metric", "check_source_totals", "check_raw_load", "inspect_staging", "inspect_join",
                    "get_lineage_and_runs", "get_model_diff", "compare_model_versions"} == names

            call = await client.post("/mcp", headers={**headers, "Mcp-Method": "tools/call", "Mcp-Name": "check_source_totals"}, json={
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "check_source_totals", "arguments": {"case_id": "case_004"}},
            })
            assert call.status_code == 200
            assert call.json()["result"]["isError"] is False
            obs = json.loads(call.json()["result"]["content"][0]["text"])
            assert obs["status"] == "ok" and obs["evidence_ids"]

            # Path traversal via case_id rejected
            trav = await client.post("/mcp", headers={**headers, "Mcp-Method": "tools/call", "Mcp-Name": "check_source_totals"}, json={
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "check_source_totals", "arguments": {"case_id": "../secret"}},
            })
            assert trav.json()["error"]["code"] == -32602

    asyncio.run(run())


def test_mcp_rfc8707_audience_mismatch_returns_403():
    auth = MCPAuthConfig(
        resource_uri="https://dii.internal/mcp",
        token_verifier=lambda tok: {"aud": "https://other-service.internal/mcp", "scope": "dii:read"},
        required_scope="dii:read",
    )
    app = create_mcp_asgi(DEMO, auth)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://dii.internal") as client:
            res = await client.post("/mcp", headers={"Authorization": "Bearer t"},
                                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert res.status_code == 403

    asyncio.run(run())


def test_service_endpoints_webhook_hmac_and_audit_log(tmp_path):
    secret = "whsec_test_123"
    audit = tmp_path / "audit.jsonl"
    app = create_app(DEMO, webhook_secret=secret, audit_log=audit)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/healthz")).json() == {"status": "ok"}
            assert (await client.get("/readyz")).status_code == 200

            inv_res = await client.post("/v1/investigate", json={"case_id": "case_004"})
            assert inv_res.status_code == 200
            data = inv_res.json()
            assert data["routing"]["status"] == "fully_explained"
            assert data["routing"]["unexplained_cents"] == 0

            bad_wh = await client.post("/v1/alerts/webhook", json={"case_id": "case_004"},
                                       headers={"X-DII-Signature": "sha256=bad"})
            assert bad_wh.status_code == 401

            body = json.dumps({"source": "elementary", "case_id": "case_004"}).encode("utf-8")
            sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
            ok_wh = await client.post("/v1/alerts/webhook", content=body,
                                      headers={"Content-Type": "application/json", "X-DII-Signature": sig})
            assert ok_wh.status_code == 200

    asyncio.run(run())
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert [entry["event"] for entry in lines] == ["investigate", "webhook_alert"]
    assert all(len(entry["report_sha256"]) == 64 for entry in lines)
