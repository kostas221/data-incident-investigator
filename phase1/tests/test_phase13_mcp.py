"""Phase 13 verification: real stdio JSON-RPC 2.0 tests for the read-only `dii mcp` server."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

PHASE1 = Path(__file__).resolve().parents[1]
REPO = PHASE1.parent
SERVER = PHASE1 / "mcp_server.py"


def _send_requests(messages: list[str]) -> list[dict]:
    env = dict(os.environ)
    driver = REPO / ".venv/dii-driver"
    if driver.is_dir():
        env["PATH"] = f"{driver}{os.pathsep}{env.get('PATH', '')}"
    proc = subprocess.run(
        [sys.executable, "-B", str(SERVER)],
        input="\n".join(messages) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=REPO,
        env=env,
        timeout=60,
        check=True,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


class Phase13MCPTests(unittest.TestCase):
    def test_tool_schemas_and_legacy_negotiation(self):
        requests = [
            {
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            {"id": 2, "method": "tools/list"},
            {
                "id": 3,
                "method": "initialize",
                "params": {"protocolVersion": "2026-07-28"},
            },
            {"id": 4, "method": "tools/list"},
            {"id": 5, "method": "tools/list", "params": []},
            {
                "id": 6,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": []},
            },
        ]
        replies = _send_requests(
            [json.dumps({"jsonrpc": "2.0", **r}) for r in requests]
        )
        by_id = {r["id"]: r for r in replies}
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2024-11-05")
        # 2026-07-28 is now negotiated with _meta metadata and server/discover support.
        self.assertEqual(by_id[3]["result"]["protocolVersion"], "2026-07-28")
        self.assertTrue(by_id[3]["result"]["_meta"]["dii.supports_discover"])
        self.assertEqual(by_id[2]["result"], by_id[4]["result"])
        self.assertEqual(by_id[5]["error"]["code"], -32602)
        self.assertEqual(by_id[6]["error"]["code"], -32602)
        for tool in by_id[2]["result"]["tools"]:
            schema = tool["inputSchema"]
            self.assertEqual(schema["$schema"], Draft202012Validator.META_SCHEMA["$id"])
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            if tool["name"] == "investigate_incident":
                self.assertTrue(
                    validator.is_valid({"preset": "shop", "route": "rules"})
                )
                self.assertFalse(validator.is_valid({"preset": "unknown"}))
                self.assertFalse(validator.is_valid({}))
            else:
                self.assertTrue(validator.is_valid({}))
            self.assertFalse(validator.is_valid({"preset": "shop", "sql": "SELECT 1"}))

    def test_mcp_stdio_roundtrip_and_negative_guards(self):
        requests = [
            json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_projects", "arguments": {}},
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "investigate_incident", "arguments": {"preset": "shop", "route": "team"}},
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "investigate_incident",
                    "arguments": {"preset": "shop", "route": "team", "timeout_worker": "pipeline"},
                },
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "investigate_incident", "arguments": {"preset": "invoices-b01", "route": "rules"}},
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "get_evaluation_summary", "arguments": {}},
            }),
            # Negative checks: invalid preset, unauthorized SQL field, unknown tool, unknown method, bad JSON
            json.dumps({
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "investigate_incident", "arguments": {"preset": "other"}},
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "investigate_incident", "arguments": {"preset": "shop", "sql": "SELECT 1"}},
            }),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "drop_table", "arguments": {}},
            }),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "unknown/method"}),
            "{not valid json",
        ]
        replies = _send_requests(requests)
        # Notification (id=None) produces no response -> 12 replies
        self.assertEqual(len(replies), 12)
        by_id = {r["id"]: r for r in replies if r["id"] is not None}

        # 1. Initialize
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "data-incident-investigator")

        # 2. Tools are strictly read-only
        tools = by_id[2]["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"list_projects", "investigate_incident", "get_evaluation_summary"})
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])

        # 3. list_projects
        projects = json.loads(by_id[3]["result"]["content"][0]["text"])
        self.assertEqual({p["preset"] for p in projects}, {"shop", "invoices-b01"})

        # 4. shop team -> complete, -700k source + -1.1M pipeline, 0 residual
        shop = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertEqual(shop["verdict"], "complete")
        self.assertEqual(shop["residual_cents"], 0)
        self.assertEqual(shop["mode"], "simulated")
        self.assertEqual(shop["rechecks"], 1)
        self.assertEqual(shop["handoffs"], 1)
        self.assertIsNotNone(shop["attribution"])

        # 5. shop team with pipeline timeout -> partial, attribution is null!
        timeout = json.loads(by_id[5]["result"]["content"][0]["text"])
        self.assertEqual(timeout["verdict"], "partial")
        self.assertEqual(timeout["residual_cents"], -1_100_000)
        self.assertIsNone(timeout["attribution"])

        # 6. invoices-b01 rules -> complete, +19,500 pipeline + +12,000 source
        inv = json.loads(by_id[6]["result"]["content"][0]["text"])
        self.assertEqual(inv["verdict"], "complete")
        self.assertEqual(inv["residual_cents"], 0)
        self.assertEqual(
            inv["accepted_effects"],
            [{"kind": "pipeline_version_effect", "cents": 19_500}, {"kind": "source_change", "cents": 12_000}],
        )

        # 7. Frozen Phase 12 evaluation summary
        ev = json.loads(by_id[7]["result"]["content"][0]["text"])
        self.assertEqual(ev["case_count"], 16)
        self.assertEqual(ev["mutation_kill"]["mutation_kill_rate"], 1.0)
        self.assertEqual(ev["routing_policy"]["decision"], "keep_team_optional_comparison")

        # 8-9. Invalid params return isError=True
        self.assertTrue(by_id[8]["result"]["isError"])
        self.assertTrue(by_id[9]["result"]["isError"])

        # 10-11. Unknown tool & unknown method return JSON-RPC errors
        self.assertEqual(by_id[10]["error"]["code"], -32602)
        self.assertEqual(by_id[11]["error"]["code"], -32601)

        # 12. Malformed JSON returns parse error
        parse_err = next(r for r in replies if r["id"] is None)
        self.assertEqual(parse_err["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
