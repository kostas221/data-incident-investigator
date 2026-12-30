# ADR-002: Integer-Cents Counterfactual Matrix & 3-Way Attribution

- **Status:** Accepted (v1.1 · 30/12/2026)
- **Context:** Comparing a previous period KPI against a current period KPI conflates data drift ($B \to C$) with code changes ($O \to N$). Furthermore, floating-point currency math introduces rounding drift, and path-dependent two-term decompositions hide cases where new data triggers a latent SQL bug (`N(B) == O(B)` while `N(C) != O(C)`).
- **Decision:**
  1. Store and verify all monetary quantities strictly as exact integer `cents` (`int` internally, decimal integer strings on JSON boundaries).
  2. Evaluate the 4-point counterfactual matrix $O(B), N(B), O(C), N(C)$ over locked read-only DuckDB snapshots.
  3. Report both the mode-appropriate sequential decomposition (`historical_published`: $[O(C)-O(B)] + [N(C)-O(C)]$; `republished_new_sql`: $[O(C)-O(B)] + ([N(C)-O(C)] - [N(B)-O(B)])$) AND the exact 3-way breakdown (`pure_data`, `baseline_code`, `interaction`) plus exact $2\times$ Shapley numerators.
  4. Reject overlapping `(stage, key)` claims and check row-level key diffs separately so zero-sum offsetting errors ($\pm 1$ cent across two keys) cannot hide behind `residual_cents == 0`.
- **Consequences:** Every reported number is reproducible without an LLM, latent data-triggered code regressions are explicitly flagged, and partial evidence cleanly degrades to `verdict="partial"` with `eligible_for_draft_pr=False`.
