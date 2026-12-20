# Demo Video Script (90–120 seconds)

**Goal:** Show a recruiter or AI Engineer how the system investigates a financial data incident, why it uses evidence-based guardrails, and what the real measurements say—in under 2 minutes.

---

### [0:00–0:20] The Business Problem
> "Imagine waking up to an alert: daily net revenue dropped from €100,000 to €82,000. That €18,000 drop could be a real business drop in the source, a data pipeline bug, or both at once. If an LLM guesses the answer or does the math itself, you can't trust it in production."

*(Visual: `viewer/index.html` header & KPI cards for `case_004`.)*

### [0:20–0:45] The Multi-Agent Architecture
> "This is Data Incident Investigator. On LangGraph, an orchestrator delegates in parallel to two specialized workers—a **data worker** that checks totals and joins, and a **pipeline worker** that inspects dbt lineage and SQL diffs. Tool permissions are enforced in code: neither worker can call the other's tools, and the orchestrator has no data tools at all."

*(Visual: Scroll to **Agent Collaboration & Tool Permissions** lane diagram on `case_004 · Dynamic Team`.)*

### [0:45–1:10] Evidence-Based Guardrails & Result
> "Every tool call writes a reproducible SQL evidence record with a deterministic SHA-256 `evidence_id`. At the end, agents submit claims **without dollar amounts**. My deterministic Python evaluator computes the exact impact from the cited evidence: here, **-€11,000 from a JOIN key change** and **-€7,000 from a real source drop**, leaving €0 unexplained. And when the source control total is missing—like in `case_005`—the system refuses to guess, proves the €11,000 pipeline bug independently, and flags `source_control.daily_totals` as missing."

*(Visual: Switch dropdown from `case_004` to `case_005` and highlight the `unexplained` KPI + `missing: source_control.daily_totals`.)*

### [1:10–1:35] Honest Engineering Findings
> "My central question was: *when does dynamic multi-agent actually beat a single agent?* Across **72 live dev runs** (8 incidents × 3 architectures × 3 attempts), the dynamic team even triggered a real Round 2 recheck on `case_004`—starting with the Data worker and calling Pipeline after seeing the join loss. Yet overall, the **single agent hit 24/24** at **$0.0022 and 6.2s** per run, versus **23/24 at $0.0061 and 14.2s** for the dynamic team. Multi-agent even introduced a 1-character evidence-ID copy typo across the handoff in `case_001`! So on well-scoped incidents, a clean single-agent harness wins on cost, speed, and reliability."

*(Visual: Switch back to `case_004` and point at the **Case 004 Direct Comparison** table.)*

### [1:35–1:55] Reproducibility & Close
> "Every run can be replayed offline with zero API keys, and the repo ships with 100+ automated tests, a frozen eval harness, and this static viewer. Check the README to reproduce the demo yourself in 60 seconds."
