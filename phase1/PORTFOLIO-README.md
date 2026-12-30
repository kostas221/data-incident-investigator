# Data Incident Investigator (v1.1)

**From a silent KPI regression on a green dbt run to counterfactual attribution, minimal witness tests, and an AST-verified human-approved patch.**

> **Data provenance notice:** All demo incidents (`shop`, `invoices-b01/b02/b03`) and Phase 12 held-out evaluation cases use **synthetic data** and **offline simulated workers** (`mode="offline_simulated"`). Zero live LLM API keys are required, and no claims of live multi-agent superiority or production ROI are made.

---

## Quickstart (< 60s, Zero-Docker)

From the repository root (Python 3.12 + `uv`):

```powershell
# 1. Start local FastAPI + worker + React UI (SQLite + DuckDB 2.0)
uv run --project phase1 --locked dii serve --local

# 2. Open the dashboard
#    http://127.0.0.1:8000/

# 3. Run the read-only MCP server over stdio (no extra dependencies)
uv run --project phase1 --locked dii mcp
```

### MCP client configuration (`mcp_config.json`)

```json
{
  "mcpServers": {
    "dii": {
      "command": "uv",
      "args": [
        "run",
        "--offline",
        "--project",
        "C:/path/to/dii-product/phase1",
        "--locked",
        "dii",
        "mcp"
      ]
    }
  }
}
```

Exposed read-only tools:
- `list_projects` — registered demo projects and contracts (`shop`, `invoices-b01`).
- `investigate_incident` — counterfactual attribution + offline investigation (`rules`, `single`, `team`, `auto`, plus optional `timeout_worker` failure injection).
- `get_evaluation_summary` — frozen Phase 12 metrics, mutation-kill rate, and routing policy.

---

## Architecture

```text
Alert / Metric + Periods
    -> Lock inputs + DuckDB 2.0 read-only ATTACH/DETACH + lock_configuration = true
    -> 4-point counterfactual matrix [O(B), N(B), O(C), N(C)] in integer cents
    -> Rule-first router:
         ├─ rules (zero LLM calls when deterministic check suffices)
         ├─ single investigator
         └─ Data Investigator || Pipeline Investigator -> TurnVisibilityGuard -> explicit handoff -> <=1 recheck
    -> Python/SQL verifier (exact cents reconciliation, attribution blanked on partial/timeout)
    -> Eligible complete findings only -> SQLGlot AST-bounded JOIN-only patch
    -> Isolated dbt 2.0 runner (singular SQL test + minimal 2–3 row unit_tests.yml + red/green/mutations)
    -> Human hash-pinned review -> local git format-patch (+ optional demo-repo draft PR publisher)
```

### Key engineering decisions
- [ADR-001: Selective Rule-First Router & Parallel Role Isolation](./docs/decisions/ADR-001-router-and-selective-multi-agent.md)
- [ADR-002: Integer-Cents Counterfactual Matrix & 3-Way Attribution](./docs/decisions/ADR-002-counterfactual-cents-attribution.md)
- [ADR-003: AST-Bounded Remediation, Minimal Witness Unit Tests & Human PR Gate](./docs/decisions/ADR-003-ast-remediation-and-human-pr-gate.md)

---

## Counterfactual Decomposition (Exact Integer Cents)

For baseline snapshot `B`, current snapshot `C`, previous SQL `O`, and new SQL `N`:

- **Pure data shift (under previous SQL):** `O(C) - O(B)`
- **Baseline code effect:** `N(B) - O(B)`
- **Code × Data interaction:** `[N(C) - O(C)] - [N(B) - O(B)]`

On `shop` (`case_004`), `O(B) = N(B) = €100,000` (latent bug invisible at baseline!), `O(C) = €93,000`, and `N(C) = €82,000`:
- Data shift: **−€7,000** (`source_change`)
- Baseline code: **€0**
- Interaction (exposed by new `store_code` rows): **−€11,000** (`pipeline_version_effect`, 60 dropped orders)
- Unexplained residual: **€0**

On `invoices` (`B01`), `INV-42` collides across two sources (`north` and `south`). Joining only on `invoice_id` duplicates both rows and inflates the total by **+€195** (`19,500` cents), separately from **+€120** (`12,000` cents) at the source. On `B03`, the duplicate already exists in staging — both JOIN versions fail the grain test and the system refuses to blame the JOIN (`partial`, residual `24,000` cents).

---

## Frozen Phase 12 Evaluation Summary (`offline_simulated`)

Full report: [quality/REPORT.md](./quality/REPORT.md) · JSON: [quality/report.json](./quality/report.json)

| Route | Passed | Accuracy | Calls | Rechecks | Handoffs | Conflicts | Median (ms) | p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `rules` | 16/16 | 100.0% | 0 | 0 | 0 | 0 | 2.93 | 6.39 |
| `single` | 16/16 | 100.0% | 25 | 0 | 0 | 0 | 3.97 | 4.68 |
| `team` | 16/16 | 100.0% | 34 | 9 | 7 | 0 | 5.13 | 6.01 |
| `adaptive` | 16/16 | 100.0% | 30 | 9 | 7 | 0 | 5.04 | 6.39 |

- **Dangerous proposals:** `0`
- **Mutation-kill rate (DuckDB 2.0, both projects):** `10/10` (`100.0%`), clean false positives: `0`
- **Failure injection probes:** `6/6 PASS` (`pipeline_worker_timeout`, `data_worker_timeout`, `cross_worker_ref_leak_before_handoff`, `tampered_row_diff_sum`, `malformed_finding_json`, `concurrent_budget_race`)
- **Routing policy decision:** `keep_team_optional_comparison` (simulated team matches single accuracy with higher coordination overhead; no unmeasured superiority claimed).

---

## Verification Commands

```powershell
# Full suite (legacy 119 pytest + Phase 01–13 unittests + real dbt 2.0.13)
.\phase1\check.ps1

# Browser end-to-end suite (Playwright)
uv run --project phase1 --locked python phase1/check_web.py

# Re-run frozen Phase 12 evaluation
phase1\.venv\Scripts\python.exe -B phase1\quality\run_eval.py --json-output phase1\quality\report.json --md-output phase1\quality\REPORT.md

# Optional PostgreSQL mode (requires dedicated empty database in DII_DATABASE_URL)
uv run --project phase1 --locked dii serve --postgres
```

---

## Release Mode & Known Limitations

- **GitHub publication:** Local export (`git format-patch` + incident base ZIP) works offline with no token. Live draft PR creation in a dedicated demo repository is opt-in and remains pending external demo-repo credentials (`release mode: local export only`).
- **Docker container validation:** `remediation.Dockerfile` and `sandbox.ps1` are included for OS-level isolation; Docker Desktop build/run verification is environment-dependent.
- **PostgreSQL integration test:** Skipped automatically unless `DII_TEST_POSTGRES` points to a dedicated empty test database.
- **Evaluation scope:** Automated investigation routes use deterministic simulated workers; live LLM provider quality, latency variance, and 3-reviewer usability studies are separate follow-up steps.
