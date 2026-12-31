# Hybrid service

The API defaults to offline. To enable live runs in a local PowerShell session
from phase1, configure OPENAI_API_KEY in phase1/.env and run

```powershell
$env:DII_ENABLE_HYBRID = '1'
.venv/Scripts/python -B serve.py --local --workers 2
```

For PostgreSQL configure DII_DATABASE_URL and replace --local with --postgres.
Set the same enable flag on every worker-only process sharing that queue.
Keep this local service on loopback. A local caller can start paid work when
enabled. No account-wide budget is enforced.

POST /v1/incidents with {"preset":"shop"} or {"preset":"invoices-b01"}.
POST /v1/incidents/{incident_id}/runs with {"mode":"hybrid","route":"auto"}.
Use a fresh Idempotency-Key header per operation and reuse the same key
on transport retry. Auto selects team for independent discovery. Single and
team are also accepted. GET /v1/runs/{run_id}/events streams routing,
llm_reserved, llm_completed, verification and state transitions.
GET /v1/runs/{run_id} includes the evidence hashes, citations, decisions
and usage. Explicit replay reuses the parent report without paid calls.

Each requested hybrid run allows eight calls at most, with $0.0075 reserved
per slot and a $0.06 estimated run cap using configured GPT-5.4 mini rates.
The cap is local to a run. Reaching the deadline stops new calls. Cancellation
cannot recall an already dispatched HTTP request.

LangGraph saves completed response fingerprints synchronously after each
round. Migration 004 stores request hashes, model tool calls and usage in
the service database. Preserve both SQLite files together, or the entire
PostgreSQL database. The worker replays local reads and reuses stored
responses only if their request hashes match. A lease expires after worker
loss. A replacement can resume with the same run ID. A reserved slot without
a confirmed response stops the run with UncertainCharge. Reconcile usage
before intentionally starting a new run. Do not clear the journal to retry.
Pruning a terminal LangGraph thread does not delete the billing journal.

Large projections are read locally in pages of 32 keys, up to 1024 keys.
The model sees grouped cardinalities and change indicators for large
projections. Group IDs expand locally. The verifier checks every expanded
key, amount, reference and SQL replay before accepting a complete diagnosis.
This service supports the two catalog presets. The separate evaluation
fixtures are not exposed as API inputs.
