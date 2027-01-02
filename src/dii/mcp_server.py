"""Stateless Streamable HTTP MCP server (baseline 2026-07-28) exposing DII read-only tools.

Security controls:
  - Origin header validation (returns 403 on disallowed Origin to prevent DNS rebinding).
  - Optional OAuth 2.1 Bearer token validation with RFC 9728 Protected Resource Metadata and
    RFC 8707 Resource Indicator (audience) binding to prevent confused-deputy token replay.
  - Strictly stateless JSON-RPC 2.0 POST handler backed by sandboxed read-only DuckDB snapshots.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dii.evidence import Investigation, safe_resolve
from dii.telemetry import span_tool
from dii.tools import TOOL_SPECS, Toolbox

MCP_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_VERSIONS = {MCP_PROTOCOL_VERSION, "2025-11-25", "2025-06-18"}
MAX_BODY_BYTES = 1_048_576  # 1 MiB DoS guard


class BodyTooLargeError(Exception):
    pass


@dataclass
class MCPAuthConfig:
    """Optional OAuth 2.1 / RFC 9728 / RFC 8707 resource-server configuration."""

    resource_uri: str | None = None
    authorization_servers: list[str] = field(default_factory=list)
    allowed_origins: set[str] = field(default_factory=set)
    # Callable(token: str) -> dict | None returning claims (e.g. {"aud": ..., "scope": ...}) or None if invalid.
    token_verifier: Callable[[str], dict[str, Any] | None] | None = None
    required_scope: str | None = None

    def protected_resource_metadata(self) -> dict[str, Any]:
        return {
            "resource": self.resource_uri or "http://localhost:8000/mcp",
            "authorization_servers": list(self.authorization_servers),
            "bearer_methods_supported": ["header"],
            "scopes_supported": [self.required_scope] if self.required_scope else ["dii:read"],
        }


def _header(headers: list[tuple[bytes, bytes]], name: str) -> str | None:
    target = name.lower().encode("latin-1")
    for k, v in headers:
        if k.lower() == target:
            return v.decode("latin-1")
    return None


def _check_origin(origin: str | None, auth: MCPAuthConfig) -> bool:
    if origin is None:
        return True
    if not auth.allowed_origins:
        parsed = urlparse(origin)
        return parsed.scheme in ("http", "https") and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    return origin in auth.allowed_origins


def _check_bearer(auth_header: str | None, auth: MCPAuthConfig) -> tuple[int, str | None]:
    """Return (0, None) when authorized, else (HTTP status, error detail)."""
    if auth.token_verifier is None:
        return 0, None
    if not auth_header or not auth_header.startswith("Bearer "):
        return 401, "missing bearer token"
    token = auth_header.removeprefix("Bearer ").strip()
    claims = auth.token_verifier(token)
    if claims is None:
        return 401, "invalid bearer token"
    # RFC 8707 Resource Indicator / audience binding check
    if auth.resource_uri:
        aud = claims.get("aud")
        aud_list = [aud] if isinstance(aud, str) else list(aud or [])
        if auth.resource_uri not in aud_list:
            return 403, f"token audience does not match resource {auth.resource_uri}"
    if auth.required_scope:
        scopes = set(str(claims.get("scope", "")).split())
        if auth.required_scope not in scopes:
            return 403, f"missing required scope {auth.required_scope}"
    return 0, None


def make_static_token_verifier(expected_token: str, resource_uri: str | None = None,
                               scope: str = "dii:read") -> Callable[[str], dict[str, Any] | None]:
    """Constant-time token verifier for single-tenant deployments or tests."""
    def verify(token: str) -> dict[str, Any] | None:
        if hmac.compare_digest(token, expected_token):
            return {"aud": resource_uri, "scope": scope}
        return None
    return verify


def handle_rpc(payload: dict[str, Any], cases_dir: Path) -> dict[str, Any]:
    """Handle one stateless JSON-RPC 2.0 MCP message."""
    rpc_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if payload.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32600, "message": "Invalid Request"}}

    if method == "initialize":
        req_ver = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
        version = req_ver if req_ver in SUPPORTED_VERSIONS else MCP_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "data-incident-investigator", "version": "0.0.1"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "tools": [
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "inputSchema": {
                            **t["input_schema"],
                            "properties": {
                                "case_id": {"type": "string", "description": "Case identifier under cases_dir."},
                                **t["input_schema"].get("properties", {}),
                            },
                            "required": ["case_id", *t["input_schema"].get("required", [])],
                        },
                    }
                    for t in TOOL_SPECS
                ]
            },
        }
    if method == "tools/call":
        name = params.get("name")
        args = dict(params.get("arguments") or {})
        case_id = args.pop("case_id", None)
        if not isinstance(name, str) or not isinstance(case_id, str) or not case_id:
            return {"jsonrpc": "2.0", "id": rpc_id,
                    "error": {"code": -32602, "message": "name and arguments.case_id are required"}}
        try:
            case_dir = safe_resolve(cases_dir, case_id)
        except ValueError as exc:
            return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": str(exc)}}
        if not (case_dir / "case.json").is_file():
            return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32004, "message": f"unknown case {case_id}"}}
        with span_tool(name, case_id=case_id, call_id=str(rpc_id or "")):
            with Investigation(case_dir) as inv:
                try:
                    out = Toolbox(inv).call(name, args)
                except TypeError as exc:
                    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": str(exc)}}
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)}],
                "isError": out["status"] == "error",
            },
        }
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


async def _send_json(send, status: int, body: dict[str, Any], extra_headers: list[tuple[bytes, bytes]] | None = None):
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(raw)).encode("ascii")),
        (b"mcp-protocol-version", MCP_PROTOCOL_VERSION.encode("ascii")),
        *(extra_headers or []),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": raw})


async def _read_body(receive, max_bytes: int = MAX_BODY_BYTES) -> bytes:
    chunks = []
    total = 0
    while True:
        msg = await receive()
        chunk = msg.get("body", b"")
        total += len(chunk)
        if total > max_bytes:
            raise BodyTooLargeError(f"request body exceeds {max_bytes} bytes")
        chunks.append(chunk)
        if not msg.get("more_body", False):
            return b"".join(chunks)


def _validate_mcp_headers(headers: list[tuple[bytes, bytes]], payload: dict[str, Any]) -> str | None:
    """Enforce MCP 2026-07-28 header-to-body consistency while preserving legacy 2025-11-25 compatibility."""
    proto = _header(headers, "mcp-protocol-version")
    method = payload.get("method")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    meta_proto = meta.get("io.modelcontextprotocol/protocolVersion")
    if proto and meta_proto is not None and str(meta_proto) != proto:
        return f"protocol_version_mismatch: header={proto} body={meta_proto}"

    hdr_method = _header(headers, "mcp-method")
    if proto == MCP_PROTOCOL_VERSION:
        if not hdr_method:
            return "missing_mcp_method_header"
        if isinstance(method, str) and hdr_method != method:
            return f"mcp_method_mismatch: header={hdr_method} body={method}"
    elif hdr_method is not None and isinstance(method, str) and hdr_method != method:
        return f"mcp_method_mismatch: header={hdr_method} body={method}"

    hdr_name = _header(headers, "mcp-name")
    body_name = params.get("name") if isinstance(params.get("name"), str) else None
    if proto == MCP_PROTOCOL_VERSION and method in ("tools/call", "prompts/get"):
        if not hdr_name:
            return "missing_mcp_name_header"
        if body_name is not None and hdr_name != body_name:
            return f"mcp_name_mismatch: header={hdr_name} body={body_name}"
    elif hdr_name is not None and body_name is not None and hdr_name != body_name:
        return f"mcp_name_mismatch: header={hdr_name} body={body_name}"
    return None


def create_mcp_asgi(cases_dir: Path | str, auth: MCPAuthConfig | None = None):
    """Create a standalone stateless Streamable HTTP MCP ASGI app."""
    cases_root = Path(cases_dir)
    cfg = auth or MCPAuthConfig()

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        headers = scope.get("headers") or []

        if path == "/.well-known/oauth-protected-resource" and method == "GET":
            await _send_json(send, 200, cfg.protected_resource_metadata())
            return

        if path != "/mcp":
            await _send_json(send, 404, {"error": "not_found"})
            return
        if not _check_origin(_header(headers, "origin"), cfg):
            await _send_json(send, 403, {"error": "forbidden_origin"})
            return
        status, err = _check_bearer(_header(headers, "authorization"), cfg)
        if status:
            extra = []
            if status == 401 and cfg.resource_uri:
                meta_url = cfg.resource_uri.removesuffix("/mcp") + "/.well-known/oauth-protected-resource"
                extra.append((b"www-authenticate", f'Bearer resource_metadata="{meta_url}"'.encode("latin-1")))
            await _send_json(send, status, {"error": err}, extra)
            return
        if method != "POST":
            await _send_json(send, 405, {"error": "method_not_allowed"})
            return
        proto = _header(headers, "mcp-protocol-version")
        if proto and proto not in SUPPORTED_VERSIONS:
            await _send_json(send, 400, {"error": f"unsupported MCP-Protocol-Version {proto}"})
            return
        try:
            raw_body = await _read_body(receive)
        except BodyTooLargeError as exc:
            await _send_json(send, 413, {"error": str(exc)})
            return
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            await _send_json(send, 400, {"jsonrpc": "2.0", "id": None,
                                           "error": {"code": -32700, "message": "Parse error"}})
            return
        if isinstance(payload, dict):
            hdr_err = _validate_mcp_headers(headers, payload)
            if hdr_err is not None:
                await _send_json(send, 400, {"error": hdr_err})
                return
        response = await asyncio.to_thread(handle_rpc, payload, cases_root)
        await _send_json(send, 200, response)

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the stateless Streamable HTTP MCP server.")
    parser.add_argument("--cases-dir", type=Path, default=Path("cases"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        import uvicorn  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SystemExit("Running dii-mcp requires uvicorn; install with `uv sync --extra server`.") from exc
    token = os.environ.get("DII_MCP_TOKEN")
    resource = os.environ.get("DII_MCP_RESOURCE", f"http://{args.host}:{args.port}/mcp")
    auth = MCPAuthConfig(
        resource_uri=resource,
        token_verifier=make_static_token_verifier(token, resource) if token else None,
    )
    uvicorn.run(create_mcp_asgi(args.cases_dir, auth), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
