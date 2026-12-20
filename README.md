# Data Incident Investigator

[Offline checks and replay](#offline)

**Revenue fell from €100,000 to €82,000. Which part of the drop is real?** In this synthetic incident, source totals fell €7,000 and a changed SQL join accounts for another €11,000. A LangGraph orchestrator follows a data worker's finding by dispatching a pipeline worker. Python checks the evidence and calculates the accepted amounts using DuckDB and dbt snapshots.

**What did multiple agents buy?** The single agent passed 24/24 attempts, compared with 23/24 for each team. The dynamic team cost about 2.8 times as much per attempt. These repeated trials on eight development incidents do not establish which design generalizes best.

[Offline example](#offline) · [All 72 measurements](benchmarks/dev.json) · [Evidence rules](docs/evidence_rules.md)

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
- **Worker timeouts:** Each worker is an async LangGraph node with `timeout` and `error_handler`. If one worker times out, its sibling's findings and prior rounds are preserved.
- **Shared budget:** Orchestrator + both workers draw from a single `Budget` (tokens and USD).
- **Evidence hallucination defense:** Unknown `evidence_id` values returned by workers are separated into `unknown_evidence_ids` and cannot pass the evaluator.

---

## 3. Six Investigation Tools & Evidence Contract

Every tool call writes one deterministic `Evidence` record per period containing the exact SQL, typed parameters, returned rows, and input file SHA-256 hashes (`status: ok | no_data | error`). Any record can be replayed offline:

```powershell
uv run dii-evidence ev_6d6382da61a6001d --replay
```

| Worker | Tools |
|---|---|
| `data` | `compare_metric`, `check_source_totals`, `inspect_join` |
| `pipeline` | `get_lineage_and_runs`, `get_model_diff`, `compare_model_versions` |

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
3. **Genuine live dynamic re-investigation occurred (1/24 `team` runs):** In `evals/dev_full_20261219/runs/case_004/team_dynamic/a1`, the orchestrator started with the `data` worker only (`2.36s`), received `F1.data` showing a current-only join loss (`7.90s`), and **dynamically triggered a Round 2 `recheck`** to the `pipeline` worker (`triggered_by: ["F1.data"]`, `11.03s`), completing cleanly at `21.27s`.
4. **Failure #1 — Evidence ID copy typo (`case_001/team_dynamic/a2`):** Diagnosis was correct (`diagnosis_correct=True`), but the orchestrator copied a 17-character `evidence_id` (`ev_42102bc1c2c2dee76` instead of 16 hex chars). The evaluator rejected the claim as nonexistent evidence. Passing long hex IDs across an extra worker→orchestrator hop creates a concrete reliability risk.
5. **Failure #2 — Missed cause / empty submission (`case_007/team_fixed/a1`):** The fixed-team orchestrator submitted 0 claims, leaving `+€5,000` unexplained (`diagnosis_correct=False`).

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
  tools.py            Six read-only investigation tools
  claims.py           Code-based Claim evaluator & renderer
  grading.py          Separate diagnosis vs evidence grading
  eval.py             Fair benchmark harness, freeze, sign test, replay (dii-eval)
  agents/
    llm.py            Provider-neutral formats (OpenAI Responses/Chat, Anthropic), Budget, ReplayLLM
    single.py         Architecture A: single agent
    team.py           Architectures B (fixed) & C (dynamic) on LangGraph
viewer/               Zero-backend static Agent Execution Viewer
scenarios/specs/      8 development scenarios across 6 families
scenarios/specs_eval/ Held-out evaluation split (currently empty)
runs/                 Local live & replay artifacts (generated)
demo/                 Synthetic snapshot, recorded tool calls and grading key
benchmarks/           Development results and summary script
docs/                 Design, evidence rules, evaluation protocol and demo script
tests/                Automated test suite
```

---

## 9. Known Limitations & Next Steps

- **Independent evaluation pending.** The current configuration has been frozen. New cases must be authored independently under the [held-out protocol](scenarios/specs_eval/README.md) before any final model runs.
- **One accepted claim per stage:** `claims.py` rejects a second claim targeting the same stage (`double count`), even if two distinct bugs affect the same model.
- **`join_only` heuristic:** `get_model_diff` checks changed SQL lines with a lightweight regex heuristic; semantic equivalence requires the accompanying same-data `version_comparison`.
- **Historical trace timestamps:** Pre-2026-12-19 traces record logical `seq` without `elapsed_s`. New runs now record monotonic `elapsed_s`.
- **Timeout token accounting:** Tokens consumed by a cancelled worker HTTP call are not reported by providers.
- **Stack note (Windows):** `dbt==2.0.13` bundles an older DuckDB driver than Python `duckdb==2.0.1`, so `builder.py` writes raw tables with `storage_compatibility_version='v1.4.0'`.

### Documentation Index

- [docs/demo_script.md](docs/demo_script.md) — 90–120s demo walkthrough script
- [docs/eval_protocol.md](docs/eval_protocol.md) — evaluation protocol & freeze rules (Greek)
- [docs/team.md](docs/team.md) — LangGraph orchestrator & workers design (Greek)
- [docs/evidence_rules.md](docs/evidence_rules.md) — evidence acceptance rules (Greek)
