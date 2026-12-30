# ADR-003: AST-Bounded Remediation, Minimal Witness Unit Tests & Human PR Gate

- **Status:** Accepted (v1.1 · 30/12/2026)
- **Context:** Allowing an LLM to emit raw SQL patches or self-approve GitHub PRs risks masking anomalies (e.g., adding `WHERE` filters that hide rows or hardcoding incident dates/IDs in tests).
- **Decision:**
  1. Restrict automatic Remediation proposals to AST-verified transformations (`SQLGlot`): every non-`JOIN ON` clause in the compiled model AST must remain structurally identical, and every referenced join key must belong to the project's declared `allowed_join_columns`.
  2. Emit a dual test artifact:
     - A **dbt singular data test** (`FULL OUTER JOIN` grouped strictly by `business_key`, classifying `missing_row`, `duplicate_row`, `date_shifted`, `amount_changed`, and `null_amount`);
     - A **dbt v2 native `unit_tests:` YAML block** containing a minimized, pseudonymized 2-to-3 row witness fixture (`witness_minimizer.py`).
  3. Require isolated Red / Green / Mutation-Kill validation inside a networkless, DuckDB 2.0 `lock_configuration=true` runner with isolated `HOME`/`DBT_PROFILES_DIR` (also verify the native OS lease directory separately on Windows).
  4. Require human approval pinned to `(base_sha, contract_hash, patch_hash, test_hash)` before an isolated Publisher process creates a GitHub Draft PR. Never auto-merge.
- **Consequences:** Unsupported complex SQL rewrites gracefully fall back to human review, while eligible join regressions receive mathematically & structurally verified Draft PRs.
