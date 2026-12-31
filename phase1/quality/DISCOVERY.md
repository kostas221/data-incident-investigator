# Adaptive routing and discovery v1

The service enables team dispatch in auto mode. On existing analyzed reports
the router respects abstention, skips clean source-only cases, checks rows
with one worker when controls are unchanged or unavailable, and uses a team
when source change and row anomalies coexist. Explicit route requests remain
available. The initial 16-case simulated run used 30 adaptive calls. The new
policy used 20 with 16 passes and zero dangerous proposals. This measures
worker dispatches only, excluding DuckDB preparation.

Run python -m quality.explore from phase1 to build and check eight separate
fixtures. The discovery harness is offline and separate from the API.
Input to each worker is a copy of the alert and a scoped read-only query
function. Source control, staged rows and published rows are never supplied
as a precomputed diagnosis. Data checks the source ledger and returns staged
key signatures. Pipeline inspects the publication. The coordinator compares
signature multisets, requests only mismatched keys from both sides, then
reconciles dates, counts and amounts. Limit each role to four distinct tools
and each detail query to 32 keys. DuckDB hashes are a screening optimization
for these small synthetic fixtures. A hash match is not proof of equality.

The answer format is verified source change, current-period contract impact,
residual in cents and key-to-reason mapping. Null means missing or conflicting
control. The baseline uses historical publication. Staged keys are unique
and expected rows are the reviewed reference in this cohort. Do not infer
causal SQL repairs from a key mismatch alone.

The included agents are deterministic test policies. The harness forces team
dispatch in auto discovery mode because both evidence streams are required.
Sequential mode runs the same probes. Rules abstains without collected data.
These fixtures check the tool interface and reconciliation, not independent
LLM planning, agent superiority or production performance. Do not use answers,
fixture definitions or check outputs as model inputs.
