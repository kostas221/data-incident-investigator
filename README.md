# Data Incident Investigator

**From a silent KPI regression on a green dbt run to counterfactual attribution, minimal witness tests, and an AST-verified human-approved patch.**

![CI Status](https://img.shields.io/github/actions/workflow/status/kostas221/data-incident-investigator/ci.yml?branch=product/incident-to-test&label=CI%20%28v1.1%20%2B%20Postgres%2017%29)

> **Data provenance notice:** The v1.1 product (`phase1/`, Phases 01–13) uses **synthetic data** and **offline simulated workers** (`mode="offline_simulated"`). Zero LLM API keys are required to run, replay, or evaluate it. The historical `v2` 72-run live benchmark (`dev_full_20261219`) is preserved separately below and remains frozen under `eval/freeze-v2.json`.

---

## Product Tour (v1.1)

| Incidents Dashboard | Investigation & 3-Way Attribution | AST Review & Export |
|---|---|---|
| ![Dashboard](docs/dashboard.png) | ![Investigation](docs/investigation.png) | ![Review](docs/review.png) |

---

## Quickstart (< 60s, Zero-Docker)

Requires Python 3.12 and [`uv`](https://docs.astral.sh/uv/).

```powershell
# 1. Start FastAPI + worker + React UI (SQLite + DuckDB 2.0)
uv run --project phase1 --locked dii serve --local
# Open http://127.0.0.1:8000/

# 2. Run the read-only MCP server over stdio (zero extra dependencies)
uv run --project phase1 --locked dii mcp
```

### Why are there two `uv.lock` files?
The root `pyproject.toml` / `uv.lock` is hashed by `eval/freeze-v2.json` to keep the legacy `v2` benchmark reproducible (`legacy-release` CI job pinned to `ad575f3`). The v1.1 product service, dbt 2.0.13 runner, React UI, and MCP server use their own isolated environment under `phase1/pyproject.toml` / `phase1/uv.lock`.

---

## What v1.1 Delivers (Phases 01–13)

1. **Exact Integer-Cents Counterfactual Attribution** ([`phase1/contract_attribution.py`](phase1/contract_attribution.py)): Evaluates `O(B), N(B), O(C), N(C)` on locked DuckDB 2.0 snapshots (`ATTACH READ_ONLY` + `DETACH` + `SET lock_configuration = true`) and decomposes:
   - Pure data shift: `O(C) - O(B)`
   - Baseline code effect: `N(B) - O(B)`
   - Code × Data interaction: `[N(C) - O(C)] - [N(B) - O(B)]`
2. **Two Independent dbt Projects** (zero case-ID branching):
   - **`shop` (`case_004`):** `O(B) = N(B) = €100,000` (latent bug invisible at baseline!), `O(C) = €93,000`, `N(C) = €82,000` → `−€7,000` source shift + `−€11,000` JOIN drop (60 orders), `€0` residual.
   - **`invoices` (`B01`–`B03`):** Composite key `[source_relation, invoice_id]`. `B01` catches cross-source `INV-42` fanout (`+€195` inflation); `B02` preserves legitimate split payments and excludes pending/void rows; `B03` detects upstream duplicate in staging and refuses to blame the JOIN (`partial`, `€240` residual).
3. **Contract-Driven Test Generator** ([`phase1/test_generator.py`](phase1/test_generator.py)): Exports a singular SQL data test (using `IS NOT DISTINCT FROM` to avoid `FULL OUTER JOIN` double counting on `NULL` dates) + a minimal **2–3 row native dbt `unit_tests.yml`** (`format: dict`) with deterministic pseudonymization. Verified red/green/mutation-controls inside real **`dbt 2.0.13`** (including fresh random seeds).
4. **AST-Bounded SQL Remediation & Scenario C01** ([`phase1/dii_v1_1_kit/ast_sql_guard.py`](phase1/dii_v1_1_kit/ast_sql_guard.py)):
   - Proves via `SQLGlot` AST that a proposed patch modifies **only** the approved `JOIN ... ON` predicate (rejects `WHERE`/`SELECT`/`GROUP BY` edits and unapproved columns).
   - **Scenario C01 detector (`detect_left_join_null_rejection`):** Flags `LEFT JOIN` queries silently collapsed into `INNER JOIN` by a null-rejecting right-table `WHERE` filter and blocks misleading JOIN-key patches (routes to manual review).
5. **Runtime Reliability Guards** ([`phase1/runtime_guards.py`](phase1/runtime_guards.py)): Role-scoped `TurnVisibilityGuard`, explicit `HandoffPacket` transfer, `ReservationLedger` in integer micro-USD (2026 `reasoning_tokens` + `cached_input_tokens` + `uncertain_quarantined` on post-send timeout), strict finding JSON parser, cancellation, and late-response history isolation.
6. **Durable Orchestration, UI & Export**: LangGraph fan-out/join with `AsyncPostgresSaver` (`LANGGRAPH_STRICT_MSGPACK=true`) or SQLite (`--local`), FastAPI + SSE timeline, React/TypeScript dashboard, Playwright E2E suite, local `git format-patch` + base ZIP export, and opt-in demo-repo draft PR publisher.
7. **Read-Only MCP Server** (`uv run --offline --project phase1 --locked dii mcp`): Exposes `list_projects`, `investigate_incident`, and `get_evaluation_summary` over JSON-RPC 2.0 stdio with zero extra dependencies.

### Architecture Decisions
- [ADR-001: Selective Rule-First Router & Parallel Role Isolation](phase1/docs/decisions/ADR-001-router-and-selective-multi-agent.md)
- [ADR-002: Integer-Cents Counterfactual Matrix & 3-Way Attribution](phase1/docs/decisions/ADR-002-counterfactual-cents-attribution.md)
- [ADR-003: AST-Bounded Remediation, Minimal Witness Unit Tests & Human PR Gate](phase1/docs/decisions/ADR-003-ast-remediation-and-human-pr-gate.md)

---

## Frozen Phase 12 Evaluation (`offline_simulated`)

Full report: [`phase1/quality/REPORT.md`](phase1/quality/REPORT.md) · JSON: [`phase1/quality/report.json`](phase1/quality/report.json)

| Route | Passed | Accuracy | Calls | Rechecks | Handoffs | Conflicts | Median (ms) | p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rules` | 16/16 | 100.0% | 0 | 0 | 0 | 0 | 2.93 | 6.39 |
| `single` | 16/16 | 100.0% | 25 | 0 | 0 | 0 | 3.97 | 4.68 |
| `team` | 16/16 | 100.0% | 34 | 9 | 7 | 0 | 5.13 | 6.01 |
| `adaptive` | 16/16 | 100.0% | 30 | 9 | 7 | 0 | 5.04 | 6.39 |

- **Dangerous proposals:** `0`
- **Mutation-kill rate (DuckDB 2.0, `shop` + `invoices`):** `10/10` (`100.0%`), clean false positives: `0`
- **Failure injection probes:** `7/7 PASS` (`pipeline_worker_timeout`, `data_worker_timeout`, `cross_worker_ref_leak_before_handoff`, `tampered_row_diff_sum`, `malformed_finding_json`, `concurrent_budget_race`, `scenario_c01_left_join_where_collapse`)
- **Real DuckDB 2.0 & OTel replay checks:** `3/3 PASS` (`shop_case_004_real_duckdb`, `invoices_b01_real_duckdb`, `otel_genai_span_export`)
- **Routing policy decision:** `keep_team_optional_comparison` (simulated team matches single accuracy with higher coordination overhead; no unmeasured superiority claimed).

---

## Verification & CI

All 3 GitHub Actions jobs run on Ubuntu with zero live LLM keys (including **live PostgreSQL 17** for `test_postgres`):
- `verify`: legacy `pytest` (119 tests), benchmark summary, viewer JS checks.
- `legacy-release`: pinned checkout of `ad575f3` confirming frozen v2 integrity.
- `phase1`: `npm ci` + `npm run build` + `git diff --exit-code -- phase1/web/dist`, DuckDB/dbt replay checks, `phase1` unittest suite (including `test_postgres`, `dbt 2.0.13`, `test_c01_ast_guard`, `test_phase12_quality`, `test_phase13_mcp`), and Playwright `check_web.py`.

Run locally on Windows:
```powershell
.\phase1\check.ps1
uv run --project phase1 --locked python phase1/check_web.py
```

### Known Limitations
- **Simulated workers in `phase1/`:** Live LLM provider integration is not yet wired into `phase1/investigation.py`.
- **Synthetic held-out report inputs in Phase 12:** The 16 held-out cases evaluate the routing/verification graph against independent oracle dicts (while Phase 05 and mutation-kill execute real DuckDB/dbt).
- **Narrow AST remediation scope:** Auto-patching targets single flat `JOIN ... ON` predicates for the two registered demos (`shop`, `invoices-b01`).
- **Release mode:** `local export only` for GitHub publishing until a dedicated demo repository & `DII_DEMO_CONFIG` token are configured. Isolated Docker validation (`phase1/sandbox.ps1`) is **verified end-to-end** on Docker Desktop 29.10.1 (`--network=none --read-only --cap-drop=ALL`, both `shop` and `invoices-b01`). External 3-reviewer usability study remains pending.

---

## Historical v2 Benchmark & Offline Replay (`dev_full_20261219`)

The original v2 evaluation (`72 live runs`, `gpt-6-luna`, `$0.317927`, 8 dev scenarios across 6 families) remains intact and replayable:

| Architecture | Success | Diagnosis | Mean Amount Error | Mean Cost | Total Cost | Mean Latency | Rechecks |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`single`** | **24/24** | **24/24** | **€0.00** | **\$0.0022** | **\$0.0525** | **6.2s** | 0 |
| **`fixed`** | 23/24 | 23/24 | €208.33 | \$0.0050 | \$0.1190 | 10.7s | 0 |
| **`team`** (dynamic) | 23/24 | **24/24** | €750.00 | \$0.0061 | \$0.1465 | 14.2s | **1** |

- Exact two-sided sign test (`team vs single`: `0 better / 1 worse / 7 tied`, `p=1.0`) — no statistically significant multi-agent gain on those 8 dev cases.
- Replay the packaged live recording offline and open the static viewer [`viewer/index.html`](viewer/index.html):
  ```bash
  uv sync --locked --python 3.12
  uv run --no-sync dii-agent demo/case_004 --arch team --replay demo/recording.json --solutions demo/answers
  uv run --no-sync python benchmarks/report.py
  uv run --no-sync pytest -q
  ```
- See [`phase1/README.md`](phase1/README.md), [`phase1/PORTFOLIO-README.md`](phase1/PORTFOLIO-README.md), [`docs/eval_protocol.md`](docs/eval_protocol.md), and [`docs/evidence_rules.md`](docs/evidence_rules.md).
