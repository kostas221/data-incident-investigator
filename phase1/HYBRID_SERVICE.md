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
enabled. The application ledger covers calls routed through this Phase 1 database.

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
Reaching the deadline stops new calls. Cancellation
cannot recall an already dispatched HTTP request.

Migration 005 adds three simultaneous limits for each new request. Amounts
are integer micro-USD. A limit of zero blocks all new requests in that scope.

| Environment variable | Scope | Default |
|---|---|---:|
| `DII_COST_PROJECT_LIMIT` | Lifetime total for one project in the ledger database | 5000000 ($5.00) |
| `DII_COST_DAILY_LIMIT` | Total for one project on the UTC date of reservation | 500000 ($0.50) |
| `DII_COST_CAMPAIGN_LIMIT` | Total across all participating projects and dates | 1000000 ($1.00) |
| `DII_COST_CAMPAIGN` | Shared campaign ID for service and evaluation processes | Interactive or evaluation entry point default |

Set the limits before a bucket is first used and use consistent settings across
processes. Each bucket retains its original ceiling. A lower configured limit
also constrains the process using it. Use the same `DII_DATABASE_URL` for the
PostgreSQL service and evaluation runners. With SQLite, evaluations default to
`phase1/runs/service.sqlite`. Set `DII_COST_SQLITE` to the same absolute path
as the service's `--db` if you override it. Set the same `DII_COST_CAMPAIGN` to
pool spending across the service and evaluations. The legacy root benchmark
keeps its existing accounting.

Each call consumes its full reservation until a confirmed receipt settles it.
Settlement releases any surplus and records the actual cost against the original
UTC date. An amount greater than the reservation remains recorded as actual
spend and reduces the capacity for later calls. An ambiguous call remains charged
at its reserved amount. Migration 005 counts newly reserved calls. Historical
receipts stay available in the provider journal and prior evaluation reports.

LangGraph saves completed response fingerprints synchronously after each
round. Migration 004 stores request hashes, model tool calls and usage in
the service database. Preserve both SQLite files together, or the entire
PostgreSQL database. The worker replays local reads and reuses stored
responses only if their request hashes match. A lease expires after worker
loss. A replacement can resume with the same run ID. A reserved slot without
a confirmed response stops the run with UncertainCharge. Reconcile usage
before intentionally starting a new run. Do not clear the journal to retry.
Pruning a terminal LangGraph thread does not delete the billing journal.

## Preflight for a live pilot

The Hybrid service uses standard Chat Completions with
`gpt-5.4-mini-2026-03-17`, `reasoning_effort=none`, `temperature=0`,
`max_completion_tokens=384`, `service_tier=default` and `store=false`.
Pricing was checked on 2027-01-01. The rates are $0.75 for input, $0.075
for cached input and $4.50 for output per million tokens.
Completion token accounting includes reasoning tokens.
[OpenAI model and pricing reference](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

Run this from `phase1`. The optional access check makes a model metadata GET
with the configured project key. It creates no completions.

```powershell
.venv/Scripts/python -B -m quality.provider_preflight --check-access
```

In the OpenAI project settings, check model access, the project's model-specific
RPM and TPM, and its spending settings. Provide observed RPM and TPM with
`--rpm` and `--tpm` to compare against the six-run pilot envelope. The
metadata GET checks model visibility. Project-specific quota values and spend
enforcement require project settings access. When available, enable a hard spend
limit as a second safeguard. Alerts alone only notify, and enforcement may lag.
[OpenAI project limits](https://help.openai.com/en/articles/9186755-managing-your-work-in-the-api-platform)

Six live route executions have a maximum local reservation of $0.36. If every
slot were dispatched within one minute, the estimated envelope is 48 requests
and 313,344 tokens. Choose a dedicated campaign and set its ledger cap before
its first use. These figures are planning estimates. The serialized UTF-8 size
check is an early payload guard, and the 6,144 input tokens used for pricing
allow overhead as an estimate. A validated receipt records actual usage even if
the completion cannot be used. An unexpected snapshot or tier and unconfirmed
HTTP failures keep the reservation. HTTP 429 is recorded without retry, and
confirmed receipts include reported rate-limit counters when available.

Existing unfinished checkpoints bound to the old model alias cannot resume
under the pinned profile. Inspect any held reservations before creating a new run.

Large projections are read locally in pages of 32 keys, up to 1024 keys.
The model sees grouped cardinalities and change indicators for large
projections. Group IDs expand locally. The verifier checks every expanded
key, amount, reference and SQL replay before accepting a complete diagnosis.
This service supports the two catalog presets. The separate evaluation
fixtures are not exposed as API inputs.
