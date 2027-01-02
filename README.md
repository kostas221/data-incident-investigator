# Data Incident Investigator

[![Offline checks](https://github.com/kostas221/data-incident-investigator/actions/workflows/ci.yml/badge.svg)](https://github.com/kostas221/data-incident-investigator/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Tests](https://img.shields.io/badge/tests-153%2B%20passing-brightgreen)
![MCP](https://img.shields.io/badge/MCP-2026--07--28-informational)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Revenue fell from €100,000 to €82,000. Which part of the drop is real?** In this synthetic incident, source totals fell €7,000 and a changed SQL join accounts for another €11,000. Python verifies every piece of evidence and calculates every euro using DuckDB, dbt v2, and `sqlglot` AST diffing — **never the LLM**.

> **TL;DR (measured, 2027-01-01):**
> - **Deterministic baseline:** **6/6** (`100%`) at **`$0.0000`**, **`0.22s`** on the 6 new fault families (`case_101`–`case_106`).
> - **LLM comparison (`single`, 3 attempts each, `store=False`):** **`gpt-6.1-terra`** hit **18/18 (`pass³ = 1.00`, `$0.0054/run`)** vs **`gpt-6-luna`** **16/18 (`pass³ = 0.67`, `$0.0009/run`)**. Recommended production design: **`--arch hybrid` (deterministic → `gpt-6.1-terra` fallback)**.
> - **Multi-agent dev benchmark (72 live runs):** `single` **24/24** vs `fixed` **23/24** vs `team` **23/24** (`2.8×` more expensive). Live evals caught 2 real prompt-vs-evaluator drift bugs and 1 code bug (`checks.py:34`).

[Live Execution Viewer](https://kostas221.github.io/data-incident-investigator/) · [Offline example](#offline) · [72 dev measurements](benchmarks/dev.json) · [Evidence rules](docs/evidence_rules.md) · [Security](SECURITY.md)

![Recorded investigation](docs/viewer.png)

## 1. Business Problem & Example Incident

When a financial metric drops unexpectedly, analytics engineers spend hours separating:
- **Source changes** (real business drops already present in upstream systems),
- **Load losses** (rows missing between the source control total and the warehouse staging layer),
- **Pipeline regressions** (SQL/JOIN changes or fan-out duplications inside dbt models), and
- **Insufficient evidence** (missing control totals that make competing hypotheses indistinguishable).

### Twin & Multi-Cause Scenarios (`case_001`–`case_008`)

| Case | Alert | Root Cause(s) | Key Lesson |
|---|---|---|---|
| `case_001` | €100k → €82k | `pipeline_join_change` (-€18k on `int_orders_with_store`) | SQL diff + same-data version comparison proves pipeline fault |
| `case_002` | €100k → €82k | `source_change` (-€18k) | Identical alert to `case_001`, opposite root cause |
| `case_003` | €100k → €82k | `insufficient_evidence` (-€18k unexplained) | Without `source_control.daily_totals`, must abstain and name missing table |
| `case_004` | €100k → €82k | `pipeline_join_change` (-€11k) + `source_change` (-€7k) | Two simultaneous causes quantified separately |
| `case_005` | €100k → €82k | `pipeline_join_change` (-€11k) + `insufficient_evidence` (-€7k unexplained) | Pipeline bug proven independently even when source control is missing |
| `case_006` | €100k → €82k | `load_loss` | Late-arriving rows missing at snapshot time |
| `case_007` | Fan-out | `join_duplication` | Duplicate dimension rows inflate JOIN output |
| `case_008` | Three causes | `source_change` + `load_loss` + `pipeline_join_change` | Motivated relaxing `source_change` rule to require agreement in at least one period |

---

## 2. Architecture (Three Compared Designs)

The repository evaluates three architectures under identical conditions (same model, snapshots, six tools, shared token/cost budget, evaluator, and grader):

- **A. Single Agent (`--arch single`):** One agent with all 6 tools ([src/dii/agents/single.py](src/dii/agents/single.py)).
- **B. Fixed Multi-Agent (`--arch fixed`):** Code dispatches fixed Round-1 questions to both workers in parallel; orchestrator only synthesizes.
- **C. Dynamic Multi-Agent (`--arch team`):** LangGraph orchestrator dynamically delegates to one or two specialized workers and may request **at most one** evidence-backed recheck round ([src/dii/agents/team.py](src/dii/agents/team.py)).

```mermaid
flowchart TD
    Alert["Metric Alert + Deployments"] --> Orch["Orchestrator (no data tools)"]
    Orch -- "assign_tasks (Round 1 / optional 1 recheck)" --> Data["Data Worker\n(compare_metric, check_source_totals, inspect_join)"]
    Orch -- "assign_tasks (parallel fan-out)" --> Pipe["Pipeline Worker\n(get_lineage_and_runs, get_model_diff, compare_model_versions)"]
    Data -- "report_finding + evidence_ids" --> Orch
    Pipe -- "report_finding + evidence_ids" --> Orch
    Orch -- "submit_report (claims WITHOUT amounts)" --> Eval["Deterministic Evaluator (src/dii/claims.py)"]
    Eval --> Out["Accepted Claims + Computed € Amounts + Unexplained Residual"]
```

### Guardrails & Fault Tolerance

- **Restricted tool permissions:** Enforced in Python per role. A worker calling another worker's tool receives an explicit error. The orchestrator has zero data tools.
- **No LLM arithmetic:** Submitting `amount_cents` causes `submit_report` to be rejected. The evaluator computes amounts directly from cited `evidence_id` records.
- **Loop prevention:** Hard cap of `MAX_ROUNDS = 2`. Any recheck must cite valid prior `finding_id` values in `triggered_by`.
- **Worker timeouts & query interruption:** Each worker is an async LangGraph node with `timeout`, `error_handler`, and `Investigation.interrupt()` (`cur.interrupt()` on DuckDB / `cancel()` on Postgres). If one worker times out, in-flight SQL aborts cleanly while sibling findings and prior rounds are preserved.
- **Atomic shared budget:** Orchestrator + both workers draw from one lock-protected `Budget` with atomic `reserve()` / `settle()` / `release()` preventing parallel overspend races.
- **Evidence visibility scoping & hallucination defense:** Unknown `evidence_id` values returned by workers are separated into `unknown_evidence_ids`, and the orchestrator can only cite `evidence_ids` actually returned in worker findings — never unseen records from `inv.evidence`.
- **Declarative config & multi-warehouse adapters:** `Investigation(case_dir, config=IncidentConfig, adapter=WarehouseAdapter)` wires validated stages/joins/timezones and read-only DuckDB or PostgreSQL 17 (`PostgresAdapter` + `AsyncPostgresSaver`, verified live in CI alongside non-root Docker builds).
- **Compound & drift-aware proofs:** `raw_load_totals` separates simultaneous `staging_change` and `load_loss`; `_pipeline_dropped` handles partial-key recoding; `_source_change` supports opt-in `calibration_tolerance_bps` drift calibration (`drift_bounded_source_totals`).

---

## 3. Seven Investigation Tools & Evidence Contract

Every tool call writes one deterministic `Evidence` record per period containing the exact SQL, typed parameters, returned rows, and input file SHA-256 hashes (`status: ok | no_data | error`). Any record can be replayed offline:

```powershell
uv run dii-evidence ev_6d6382da61a6001d --replay
```

| Worker | Tools |
|---|---|
| `data` | `compare_metric`, `check_source_totals`, `inspect_staging`, `inspect_join` |
| `pipeline` | `get_lineage_and_runs`, `get_model_diff`, `compare_model_versions` |

- `inspect_staging` reconciles `raw.orders` (under the authoritative metric definition) against `main.stg_orders`, separating staging SQL bugs (`staging_change`) from true ingestion loss (`load_loss`).
- `get_model_diff` uses **`sqlglot` AST diffing** (`read="duckdb"`) to classify `join_only`, preventing `WHERE ... AND ...` regressions from being mislabeled as join changes.

See [docs/evidence_rules.md](docs/evidence_rules.md) and [docs/tools.md](docs/tools.md) for the full contract.

---

## 4. Agent Execution Viewer (Zero API Keys)

Open [`viewer/index.html`](viewer/index.html) directly in a browser (no server or API keys required). It visualizes **6 real sanitized live runs** from `evals/`:

- `case_004` — **Dynamic Team (Recorded recheck)**: Round 1 Data only → `F1.data` triggered Round 2 Pipeline recheck.
- `case_004` — **Dynamic Team (Parallel Round 1)** & **Single Agent (Live)** available separately in the selector.
- `case_005` — **Dynamic Team (Missing Evidence)**: `source_control.daily_totals` absent → partial explanation + abstention.
- `case_001` — **Dynamic Team (Genuine Failure: ID Typo)**: right diagnosis, rejected 17-char hallucinated `evidence_id`.
- `case_007` — **Fixed Team (Genuine Failure: Missed Cause)**: submitted 0 claims, missed +€5,000 join duplication.

The viewer ships with its data. Regenerating it requires the original private run directories:

```powershell
uv run python viewer/build_data.py
```

---

## 5. Development Benchmark Results (Measured, `dev_full_20261219`)

**Experiment:** `8 dev cases × 3 architectures × 3 attempts = 72 live runs` · Model: `gpt-6-luna` (OpenAI Responses API) · Estimated cost: **\$0.317927** · Duration: **12m 34s** · Budget cap: `150,000 tokens / $1.00 per run` · Held-out `eval` split: **not yet authored/run**.

| Architecture | Success | Diagnosis | Mean Amount Error | Mean Cost | Cost / Success | Total Cost | Mean Tokens | Mean Tool Calls | Mean Latency | Rechecks | Timeouts |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`single`** | **24/24** | **24/24** | **€0.00** | **\$0.0022** | **\$0.0022** | **\$0.0525** | **7,563** | **6.2** | **6.2s** | 0 | 0 |
| **`fixed`** | 23/24 | 23/24 | €208.33 | \$0.0050 | \$0.0052 | \$0.1190 | 13,502 | 7.2 | 10.7s | 0 | 0 |
| **`team`** (dynamic) | 23/24 | **24/24** | €750.00 | \$0.0061 | \$0.0064 | \$0.1465 | 17,185 | 8.4 | 14.2s | **1** | 0 |

### Per-Case Success (`success / 3 attempts`)

| Case | `single` | `fixed` | `team` |
|---|---|---|---|
| `case_001` | 3/3 | 3/3 | 2/3 |
| `case_002` | 3/3 | 3/3 | 3/3 |
| `case_003` | 3/3 | 3/3 | 3/3 |
| `case_004` | 3/3 | 3/3 | 3/3 |
| `case_005` | 3/3 | 3/3 | 3/3 |
| `case_006` | 3/3 | 3/3 | 3/3 |
| `case_007` | 3/3 | 2/3 | 3/3 |
| `case_008` | 3/3 | 3/3 | 3/3 |

Exact two-sided sign test over cases (ties dropped): `team vs single` (`0 better / 1 worse / 7 tied`, `p=1.0`), `fixed vs single` (`0 better / 1 worse / 7 tied`, `p=1.0`), `team vs fixed` (`1 better / 1 worse / 6 tied`, `p=1.0`). **No statistically significant advantage for multi-agent on these 8 dev cases.**

### Key Engineering Findings & Failure Analysis

1. **Single agent won on cost, speed, and reliability on this task size:** `single` achieved `24/24` at **2.8× lower cost** (`$0.0022` vs `$0.0061`) and **2.3× lower latency** (`6.2s` vs `14.2s`) than `team`. On well-scoped incidents with 6 read-only tools, orchestration overhead did not beat a clean single-agent harness.
2. **Pilot caught a real prompt-vs-evaluator drift bug:** In the 6-run pilot (`pilot_20261219`, `\$0.0262`), all 3 architectures failed `case_008` by omitting `source_change` (-€4,000). Root cause: `CONTRACT` in [src/dii/agents/single.py](src/dii/agents/single.py) still required source↔load equality *"in each period"* after `claims.py` had been relaxed to *"at least one period"*. After fixing that single line, `case_008` passed **9/9** in `dev_full_20261219`.
3. **Live dynamic recheck caveat (`case_004/team_dynamic/a1`):** Inspecting `demo/recording.json` revealed that in Round 1 the orchestrator emitted two separate `assign_tasks` calls (`data` and `pipeline`). Because `team.py` accepted only one `assign_tasks` per turn, the `pipeline` task was rejected in Round 1 and re-issued in Round 2. Prompts now explicitly instruct the orchestrator to bundle both workers inside a single `assign_tasks` call.
4. **Failure #1 — Evidence ID copy typo (`case_001/team_dynamic/a2`):** Diagnosis was correct (`diagnosis_correct=True`), but the orchestrator copied a 17-character `evidence_id` (`ev_42102bc1c2c2dee76` instead of 16 hex chars). **Fixed:** `submit_report` now pre-validates unknown `evidence_ids` before closing a run (without overwriting previously valid `claims`).
5. **Failure #2 — Missing duplication summary (`case_007/team_fixed/a1`):** Originally mislabeled as a synthesis omission. In fact, `checks.py:summarize()` omitted `duplicated_rows` / `duplicated_cents`, so the orchestrator correctly refused to trust the worker's narrative without matching evidence summaries. **Fixed:** `summarize()` now reports both dropped and duplicated rows/amounts.

### 5b. Model & Architecture Selection on 6 New Scenarios (`case_101`–`case_106`, 2027-01-01)

After adding `stg_status_filter_bug`, `stg_timezone_dst_bug`, `where_filter_regression`, `compound_same_model`, `opposite_sign_causes`, and `missing_control_with_fanout` (all authored locally to test the upgraded rules — not yet a blind third-party split), we compared `baseline`, `gpt-6-luna`, and `gpt-6.1-terra` with real 2027-01-01 OpenAI pricing (`store=False`, `freeze matches`):

| Option | Success | `pass^3` | Mean Amount Error | Mean Cost / Run | Mean Tokens | Mean Latency |
|---|---:|---:|---:|---:|---:|---:|
| **`baseline`** (deterministic) | **6/6** (100%) | **1.00** | €0.00 | **$0.0000** | 0 | **0.22s** |
| **`gpt-6-luna`** (`single`, `$0.10/$0.50/$0.01`) | 16/18 (88.9%) | 0.67 | €196.29 | $0.0009 | 9,284 | 4.72s |
| **`gpt-6.1-terra`** (`single`, `$1.00/$5.00/$0.05`) | **18/18** (100%) | **1.00** | **€0.00** | $0.0054 | **8,012** | 8.37s |

*Note:* The initial run (`v1`) caught another prompt-vs-evaluator drift bug: `CONTRACT` still said *"Each stage may be explained by at most one claim"* after compound claims were enabled (`case_104` went from `0/3` to `3/3` on both models after fixing that sentence and clarifying `staging_change` vs `load_loss` overlap). **Production recommendation:** `--arch hybrid` with `gpt-6.1-terra` (`$0.0000` when deterministic rules explain the incident; `$0.0054` fallback otherwise). Note also that `benchmarks/dev.json` used conservative `$0.10/$2.00/$0.10` prices for `gpt-6-luna` rather than `$0.10/$0.50/$0.01`.

### 5c. Production Platform Layer (Phase 4)

- **Adapters & dbt v2:** `src/dii/adapters/` (`IncidentConfig`, `DuckDBAdapter`, optional `PostgresAdapter`, `MetricContract`, `dbt_v2_column_lineage`). `PostgresAdapter` and `AsyncPostgresSaver` are verified live against **`postgres:17-alpine`** (`tests/test_postgres_integration.py`, opt-in via `DII_TEST_POSTGRES_DSN`).
- **Observability & Routing:** OpenTelemetry GenAI spans (`src/dii/telemetry.py`, `gen_ai.invoke_agent`, `gen_ai.execute_tool`), deterministic owner routing (`src/dii/routing.py`), and durable execution helpers (`src/dii/durable.py`).
- **Stateless Streamable HTTP MCP (`2026-07-28`) & ASGI 3.0 Service:** `dii-mcp` (`src/dii/mcp_server.py`) and `src/dii/service.py` with hostname-safe `Origin` checks, 1 MiB body limits, OAuth 2.1 / `RFC 9728` / `RFC 8707`, fail-closed HMAC webhooks, and hash-chained `audit.jsonl`.
- **Container verified:** `docker build` + live smoke test on Docker `29.8.0` (`uid=1000(dii)`, `HEALTHCHECK`, `401`/`403`/`200` MCP checks, Linux replay identical to recording). See `Dockerfile`, `docker-compose.yml`, `SECURITY.md`, and `LICENSE`.

---

## 6. Evaluation Protocol & Integrity

See [docs/eval_protocol.md](docs/eval_protocol.md) and [src/dii/eval.py](src/dii/eval.py).

- **Family-level dev/eval isolation:** `dii-eval` refuses to run if any fault `family` appears in both `scenarios/specs/` (dev) and `scenarios/specs_eval/` (held-out).
- **Freeze integrity.** The current fingerprint matches the recorded prompts, tool definitions and listed source files. The development experiment preceded that freeze. Model options, budgets and prices are recorded separately in [dev.json](benchmarks/dev.json).
- **Per-case statistics:** Exact two-sided `sign_test` over cases (ties dropped), always reported alongside absolute counts (`k/N`).
- **Offline replay.** One full investigation is packaged for local playback. The other 71 measurements are numerical records. Their raw transcripts are excluded.

<a id="offline"></a>

## 7. Quick start without API keys

Install uv and open a terminal in the project directory. The initial dependency download requires network access. Playback makes no model calls.

~~~bash
uv sync --locked --python 3.12
uv run --no-sync dii-agent demo/case_004 --arch team --replay demo/recording.json --solutions demo/answers
uv run --no-sync python benchmarks/report.py
uv run --no-sync pytest -q
~~~

Open **viewer/index.html** from the downloaded folder in a browser. Select the first investigation and look for the recheck of F1.data. Then compare a failed run and a missing-evidence run. No server is required.

The replay uses recorded function calls with remapped call IDs and runs the SQL tools against the original synthetic DuckDB snapshot. Only the required dbt metadata is included. The evaluator alone reads the answer key. Expected output includes **tool results identical to the recording** and **success=True**. Tokens and costs shown in a replay refer to the recorded calls. Replay checks deterministic tool behavior, not another independent model decision.

**Separate development workspace.** To create new snapshots in an empty checkout use `uv run dii-build`, then `uv run dii-check cases/case_001`. Do not rebuild existing research snapshots in place. New invocation IDs change evidence IDs. The packaged demo is independent of those working directories.

## 8. Repository Structure

```text
src/dii/
  baseline.py         Deterministic reference investigator (dii-check)
  builder.py          Scenario builder (DuckDB + dbt v2)
  evidence.py         Investigation & deterministic Evidence records
  tools.py            Eight read-only investigation tools (including check_raw_load & inspect_staging)
  claims.py           Code-based Claim evaluator & renderer
  grading.py          Separate diagnosis vs evidence grading
  eval.py             Fair benchmark harness, freeze, sign test, replay (dii-eval)
  agents/
    llm.py            Provider-neutral formats (OpenAI Responses/Chat, Anthropic), Budget, ReplayLLM
    single.py         Architecture A: single agent
    team.py           Architectures B (fixed) & C (dynamic) on LangGraph
viewer/               Zero-backend static Agent Execution Viewer
scenarios/specs/      8 development scenarios across 6 families
scenarios/specs_eval/ Held-out evaluation split (6 fault families: case_101-case_106)
runs/                 Local live & replay artifacts (generated)
demo/                 Synthetic snapshot, recorded tool calls and grading key
benchmarks/           Development results and summary script
docs/                 Design, evidence rules, evaluation protocol and demo script
tests/                Automated test suite
```

---

## 9. Known Limitations & Next Steps

- **Blind independent evaluation pending.** `scenarios/specs_eval/` now holds 6 locally authored cases (`case_101`–`case_106`) across 6 new fault families, verified with `baseline`, `gpt-6-luna`, and `gpt-6.1-terra`. A larger blind third-party split is still needed before claiming broad generalization.
- **Overlapping positive stage effects:** `claims.py` allows distinct `join_duplication` + negative SQL-change claims on the same stage (e.g., `case_104`), and blocks two positive claims (`join_duplication > 0` + `pipeline_* > 0`) on the same stage to prevent silent double counting.
- **Simultaneous `staging_change` + `load_loss`:** Handled cleanly via `raw_load_totals` (`check_raw_load`), which reconciles `source_control.daily_totals` directly against `raw.orders`; `claims.py` rejects bare `source_totals` as proof of `load_loss` unless paired with zero-effect `staging_reconciliation`.
- **Cloud connectors & live integrations pending:** `WarehouseAdapter` supports DuckDB (sandboxed) and optional Postgres; BigQuery/Snowflake/MotherDuck, external OAuth 2.1 IdP, Slack/PagerDuty/Jira clients, and live OTLP collector tests remain future work.
- **Stack note (Windows):** `dbt==2.0.13` bundles an older DuckDB driver than Python `duckdb==2.0.1`, so `builder.py` writes raw tables with `storage_compatibility_version='v1.4.0'`.

### Documentation Index

- [docs/demo_script.md](docs/demo_script.md) — 90–120s demo walkthrough script
- [docs/eval_protocol.md](docs/eval_protocol.md) — evaluation protocol & freeze rules (Greek)
- [docs/team.md](docs/team.md) — LangGraph orchestrator & workers design (Greek)
- [docs/evidence_rules.md](docs/evidence_rules.md) — evidence acceptance rules (Greek)
