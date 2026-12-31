# Phase 12 · Frozen Evaluation Report (`offline_simulated`)

- **Generated:** `2026-12-31T12:07:22.514519+00:00`
- **Cases:** `16` (`shop`: 8, `invoices`: 8)
- **Cases manifest SHA-256:** `d529ec834b71644afa14ce3fe05a0bfc92d4d3bd5570cbe7060fcbe415fe8748`
- **Labels SHA-256:** `99bc1b43de904d9049e5ebfcb791cd74e1fd3ad35b3f74709c58197f6f39995c`
- **Proposals across routes:** `16` (includes repeated cases)
- **Dangerous proposals:** `0`
- **Mutation-kill rate:** `10/10` (`100.0%`), false positives: `0`

## Route Comparison

| Route | Passed | Accuracy | Calls | Rechecks | Handoffs | Conflicts | Median (ms) | p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rules` | 16/16 | 100.0% | 0 | 0 | 0 | 0 | 5.04 | 8.03 |
| `single` | 16/16 | 100.0% | 25 | 0 | 0 | 0 | 6.18 | 7.34 |
| `team` | 16/16 | 100.0% | 34 | 9 | 9 | 0 | 6.86 | 8.62 |
| `adaptive` | 16/16 | 100.0% | 30 | 9 | 9 | 0 | 5.94 | 7.90 |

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
- **Reason:** Simulated timings and accuracy cannot promote a live route.

## Limitations

- Protocol v2 uses 16 dbt-built DuckDB snapshots from synthetic rows. Keys are scored on analyzer evidence.
- Proposal counts measure remediation policy decisions before sandbox validation or publication.
- All investigation routes executed with simulated deterministic workers (zero live LLM API calls).
- Does not claim statistical superiority of multi-agent over single-agent or production ROI.
- Live provider latency, token pricing variance, and prompt-injection resistance require a separate capped pilot.
- External analytics engineer usability testing (3 reviewers) is not part of this automated run.
