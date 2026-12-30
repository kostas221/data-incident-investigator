# Phase 12 · Frozen Evaluation Report (`offline_simulated`)

- **Generated:** `2026-12-30T20:10:58.040484+00:00`
- **Cases:** `16` (`shop`: 8, `invoices`: 8)
- **Cases manifest SHA-256:** `4e2663f23182107f0650f734820eaf8bdb2ed6fde61456bd2563575ee41607b6`
- **Dangerous proposals:** `0`
- **Mutation-kill rate:** `10/10` (`100.0%`), false positives: `0`

## Route Comparison

| Route | Passed | Accuracy | Calls | Rechecks | Handoffs | Conflicts | Median (ms) | p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rules` | 16/16 | 100.0% | 0 | 0 | 0 | 0 | 2.91 | 7.01 |
| `single` | 16/16 | 100.0% | 25 | 0 | 0 | 0 | 3.96 | 6.26 |
| `team` | 16/16 | 100.0% | 34 | 9 | 7 | 0 | 5.13 | 7.86 |
| `adaptive` | 16/16 | 100.0% | 30 | 9 | 7 | 0 | 5.15 | 7.11 |

## Failure Injection

| Probe | Result |
|---|---|
| `pipeline_worker_timeout` | PASS |
| `data_worker_timeout` | PASS |
| `cross_worker_ref_leak_before_handoff` | PASS |
| `tampered_row_diff_sum` | PASS |
| `malformed_finding_json` | PASS |
| `concurrent_budget_race` | PASS |
| `scenario_c01_left_join_where_collapse` | PASS |

## Real Snapshot & OTel Replay Checks

| Check | Result |
|---|---|
| `shop_case_004_real_duckdb` | PASS |
| `invoices_b01_real_duckdb` | PASS |
| `otel_genai_span_export` | PASS |

## Routing Activation Policy (Section 09)

- **Decision:** `keep_team_optional_comparison`
- **Reason:** Offline simulated team matches single accuracy without >=2 extra solved cases or >=20% lower median latency; keep team as explicit comparison mode pending live evaluation.

## Limitations

- All investigation routes executed with simulated deterministic workers (zero live LLM API calls).
- Does not claim statistical superiority of multi-agent over single-agent or production ROI.
- Live provider latency, token pricing variance, and prompt-injection resistance require a separate capped pilot.
- External analytics engineer usability testing (3 reviewers) is not part of this automated run.
