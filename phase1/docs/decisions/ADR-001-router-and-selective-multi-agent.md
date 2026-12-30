# ADR-001: Selective Rule-First Router & Parallel Role Isolation

- **Status:** Accepted (v1.1 · 30/12/2026)
- **Context:** Multi-agent benchmarks in 2026 (*The Collaboration Tax*, EMNLP 2026; *DataTrace*, Nov 2026; *HierarchicalRCA*, Dec 2026; Google Research 180-config scaling study) show that parallel subagents outperform a single agent only when hypotheses are decomposable across distinct evidence sources, and degrade accuracy or inflate cost when rules or a single tool loop suffice.
- **Decision:**
  1. Execute deterministic checks (`baseline.py` + `reconcile.py`) first. Terminate immediately with `$0` LLM spend whenever deterministic checks satisfy all declared contracts.
  2. Use a deterministic function router (`router.py`)—never uncalibrated LLM self-confidence—to pick:
     - `rules` when open hypotheses = 0;
     - `single` when open hypotheses = 1;
     - `parallel_team` (`Data Investigator` || `Pipeline Investigator`) only when $\ge 2$ independent hypotheses exist across distinct evidence domains (`source/loading` vs `SQL/lineage`) and reserved budget covers both calls.
  3. Freeze visible evidence IDs per `(run_id, role, response_turn)` at turn start (`TurnVisibilityGuard`) and require explicit `HandoffPacket` transfers before cross-role citations.
- **Consequences:** Eliminates gratuitous LLM spend on trivial incidents, prevents same-turn hallucinated ref citations, and preserves benchmark comparability via explicit `route=forced_team` / `route=single` overrides.
