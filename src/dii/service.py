"""Production ASGI 3.0 HTTP service: health checks, investigation API, HMAC webhooks, audit log, and MCP.

Zero extra mandatory dependencies (compatible with uvicorn, hypercorn, or httpx.ASGITransport).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dii import baseline as baseline_mod
from dii.adapters.config import IncidentConfig, default_config
from dii.claims import evaluate
from dii.evidence import Investigation, safe_resolve
from dii.mcp_server import BodyTooLargeError, MCPAuthConfig, _header, _read_body, _send_json, create_mcp_asgi
from dii.routing import route_evaluation
from dii.telemetry import current_trace_id, record_evaluation, span_agent

_AUDIT_LOCK = threading.Lock()


def verify_webhook_signature(body: bytes, signature_header: str | None, secret: str) -> bool:
    """Verify `X-DII-Signature: sha256=<hex>` using constant-time HMAC comparison."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_header.strip(), expected)


def _append_audit(audit_log: Path | None, entry: dict[str, Any]) -> None:
    if audit_log is None:
        return
    with _AUDIT_LOCK:
        audit_log.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = "0" * 64
        if audit_log.exists():
            lines = [ln for ln in audit_log.read_text(encoding="utf-8").splitlines() if ln]
            if lines:
                prev_hash = hashlib.sha256(lines[-1].encode("utf-8")).hexdigest()
        chained = {**entry, "prev_audit_sha256": prev_hash}
        with open(audit_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(chained, ensure_ascii=False, sort_keys=True) + "\n")


def investigate_case_service(
    case_dir: Path,
    config: IncidentConfig,
    *,
    adapter: Any = None,
) -> dict[str, Any]:
    """Run deterministic baseline investigation with OTel GenAI tracing and owner routing."""
    case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    with span_agent("baseline", case_id=case_meta["case_id"], arch="baseline", model="deterministic") as span:
        with Investigation(case_dir, config=config, adapter=adapter) as inv:
            report = baseline_mod.investigate(inv)
            ev = evaluate(
                report,
                inv.evidence,
                inv.case,
                inv.snapshot_sha256,
                calibration_tolerance_bps=config.calibration_tolerance_bps,
            )
            record_evaluation(span, ev)
            routing = route_evaluation(ev, inv.case["alert"], config)
            report_json = report.to_json()
            report_sha = hashlib.sha256(json.dumps(report_json, sort_keys=True).encode("utf-8")).hexdigest()
            return {
                "case_id": inv.case["case_id"],
                "snapshot_sha256": inv.snapshot_sha256,
                "report_sha256": report_sha,
                "trace_id": current_trace_id(),
                "report": report_json,
                "routing": routing,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }


def create_app(
    cases_dir: Path | str,
    *,
    config: IncidentConfig | None = None,
    webhook_secret: str | None = None,
    allow_unsigned_webhooks: bool = False,
    audit_log: Path | str | None = None,
    mcp_auth: MCPAuthConfig | None = None,
):
    """Create the production ASGI 3.0 application (webhooks fail closed unless secret is configured)."""
    cases_root = Path(cases_dir)
    cfg = config or default_config()
    audit_path = Path(audit_log) if audit_log is not None else None
    mcp_app = create_mcp_asgi(cases_root, mcp_auth)

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        headers = scope.get("headers") or []

        if path in ("/mcp", "/.well-known/oauth-protected-resource"):
            await mcp_app(scope, receive, send)
            return

        if path == "/healthz" and method == "GET":
            await _send_json(send, 200, {"status": "ok"})
            return

        if path == "/readyz" and method == "GET":
            ready = await asyncio.to_thread(cases_root.is_dir)
            await _send_json(send, 200 if ready else 503, {"ready": ready, "cases_dir": str(cases_root)})
            return

        if path == "/v1/investigate" and method == "POST":
            try:
                raw_body = await _read_body(receive)
            except BodyTooLargeError as exc:
                await _send_json(send, 413, {"error": str(exc)})
                return
            try:
                body = json.loads(raw_body.decode("utf-8"))
                case_id = str(body["case_id"])
                case_dir = safe_resolve(cases_root, case_id)
            except Exception as exc:
                await _send_json(send, 400, {"error": f"invalid request: {exc}"})
                return
            if not (await asyncio.to_thread((case_dir / "case.json").is_file)):
                await _send_json(send, 404, {"error": f"unknown case {case_id}"})
                return
            result = await asyncio.to_thread(investigate_case_service, case_dir, cfg)
            await asyncio.to_thread(_append_audit, audit_path, {
                "event": "investigate",
                "case_id": result["case_id"],
                "snapshot_sha256": result["snapshot_sha256"],
                "report_sha256": result["report_sha256"],
                "trace_id": result["trace_id"],
                "status": result["routing"]["status"],
                "owners": [n["owner_team"] for n in result["routing"]["notifications"]],
                "timestamp": result["timestamp"],
            })
            await _send_json(send, 200, result)
            return

        if path == "/v1/alerts/webhook" and method == "POST":
            if not webhook_secret and not allow_unsigned_webhooks:
                await _send_json(send, 503, {"error": "webhook_secret is not configured"})
                return
            try:
                raw_body = await _read_body(receive)
            except BodyTooLargeError as exc:
                await _send_json(send, 413, {"error": str(exc)})
                return
            if webhook_secret:
                sig = _header(headers, "x-dii-signature")
                if not verify_webhook_signature(raw_body, sig, webhook_secret):
                    await _send_json(send, 401, {"error": "invalid webhook signature"})
                    return
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                case_id = str(payload["case_id"])
                case_dir = safe_resolve(cases_root, case_id)
            except Exception as exc:
                await _send_json(send, 400, {"error": f"invalid webhook payload: {exc}"})
                return
            if not (await asyncio.to_thread((case_dir / "case.json").is_file)):
                await _send_json(send, 404, {"error": f"unknown case {case_id}"})
                return
            result = await asyncio.to_thread(investigate_case_service, case_dir, cfg)
            await asyncio.to_thread(_append_audit, audit_path, {
                "event": "webhook_alert",
                "source": payload.get("source", "unknown"),
                "case_id": result["case_id"],
                "snapshot_sha256": result["snapshot_sha256"],
                "report_sha256": result["report_sha256"],
                "trace_id": result["trace_id"],
                "status": result["routing"]["status"],
                "owners": [n["owner_team"] for n in result["routing"]["notifications"]],
                "timestamp": result["timestamp"],
            })
            await _send_json(send, 200, result)
            return

        await _send_json(send, 404, {"error": "not_found"})

    return app
