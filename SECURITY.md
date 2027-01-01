# Security Policy & Threat Model

## Built-in Security Controls

1. **Read-Only Sandboxed Warehouse Access**
   - `dii.snapshot.open_readonly()` opens DuckDB snapshots with `read_only=True`, sets `enable_external_access = false`, and locks the database configuration (`lock_configuration = true`) so untrusted model SQL cannot read host files, load extensions, or escape the snapshot.
   - `dii.evidence.safe_resolve()` enforces `.resolve().is_relative_to(base.resolve())` on all case, snapshot, SQL, and artifact reads to block path traversal.

2. **No LLM Arithmetic & Evidence Binding**
   - Agents cannot submit `amount_cents`; deterministic Python evaluators compute all financial figures from SHA-256-verified evidence bound to `(case_id, run_id, snapshot_sha256, metric, periods)`.
   - `submit_report` pre-validates evidence IDs before closing a run.

3. **LLM Data Retention & Secret Handling**
   - `LiveOpenAILLM` defaults to `store=False` (Zero Data Retention) on the OpenAI Responses API.
   - `load_env_file()` only reads `--env-file`, `./.env`, or `<repo>/.env` (never parent directories).
   - `_describe_error()` redacts `Bearer`, `sk-*`, `sk_*`, `AIza*`, `AKIA*`, `x-api-key`, `api_key`, and `access_token` values.

4. **MCP Server (`2026-07-28` Stateless Streamable HTTP)**
   - Validates the `Origin` header (`403 Forbidden` on disallowed origins to prevent DNS rebinding).
   - Supports OAuth 2.1 Bearer tokens with RFC 9728 Protected Resource Metadata (`/.well-known/oauth-protected-resource`) and RFC 8707 Resource Indicator (`aud`) binding.

5. **Webhook Verification & Audit Trail**
   - `POST /v1/alerts/webhook` verifies `X-DII-Signature: sha256=<hmac>` in constant time (`hmac.compare_digest`).
   - Every investigation appends a SHA-256 `report_sha256` and `snapshot_sha256` audit record.

## Remaining Production Requirements

- Terminate TLS at your reverse proxy / ingress before exposing `/mcp` or `/v1/*`.
- Integrate an external OAuth 2.1 authorization server (e.g., Auth0, Entra ID, Keycloak) rather than static bearer tokens for multi-user deployments.
- Add prompt-injection red-team evaluation cases before enabling autonomous routing on untrusted SQL comments or external catalog descriptions.

## Reporting a Vulnerability

Open a private security advisory on GitHub for `kostas221/data-incident-investigator`. Do not post real credentials, API keys, or customer warehouse data in public issues.
