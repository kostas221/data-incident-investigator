# Phases 01–11 · Data investigation and verified SQL remediation

## Phase 11 · Git export and optional GitHub App publisher

**Release mode · Local export only.** GitHub transport tests use a simulated server. A human-approved draft in a separate demo repository remains a release check. No key, account or access to GitHub is needed for local export.

Start the application using the command below. After validation and approval, use **Download Git patch** and **Incident base ZIP**. The ZIP contains the reviewed dbt project at its broken model version. The Git mail patch changes exactly that model and adds two tests. The default `GET /v1/proposals/{id}/patch` response is the mail patch. Use `?format=base` for the ZIP or `?format=diff` for the original SQL-only preview. Exports are logged. Git must be installed. The exporter replays git am in a temporary Git repository and checks the resulting tree before returning the bytes.

Try the downloads in a **new empty working directory** beside both files, with a local Git identity configured.

~~~powershell
Expand-Archive ./incident-base.zip -DestinationPath ./replay
Set-Location ./replay
git init -b main
git -c core.autocrlf=false add .
git commit -m "Incident fixture"
git am ../0001-dii.patch
git show --stat
~~~

The base SHA in an incident report fingerprints the original SQL bytes. The GitHub destination pins a separate Git commit SHA. The repo checkout already has the fixed SQL. Do not apply a demo patch there.

### Optional publisher setup

1. Use a separate, dedicated demo repository containing the exact unmodified contents of the base ZIP on main. Keep the same line endings, paths and modes. Extra files, including workflows and hooks, change the tree and block publishing. The original source repository is explicitly excluded. Obtain the numeric repository ID and main commit SHA from the demo repository.
2. Put this non-secret configuration in a trusted file outside the repository. Set the environment variable `DII_DEMO_CONFIG` to its absolute path for the service and publisher. Replace the illustrative fields. The reviewer must match the OS login of the operator running the publisher.

~~~json
{
  "preset": "shop",
  "repository": "example/dii-demo",
  "repository_id": 123,
  "base": "main",
  "base_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "reviewer": "local-reviewer"
}
~~~

3. Validate a fresh proposal and inspect the destination before approving. Earlier local approvals do not authorize a new target. **Request draft PR** and **Confirm draft request** explicitly queue publication. The API accepts only the proposal and destination hashes plus an Idempotency-Key. The proposal ID is visible under GitHub draft. The API never accepts tokens, repository URLs or patches for publication.
4. On the trusted reviewer's machine run `uv run --project phase1 --locked python phase1/publisher.py --db runs/service.sqlite PROPOSAL_ID` from the repository root, using the same database as the service. Alternatively replace the DB flag and path with `--postgres` and provide DII_DATABASE_URL. Confirm the full proposal hash from the review panel. At the hidden terminal prompt supply a fresh [GitHub App installation access token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) scoped to exactly this repository with Contents and Pull requests write permissions. The app installation and token issuance are external. Keep the App private key and token out of the web service, config file, logs and command line.
5. Publication uses a stable branch per proposal, verifies the entire base and candidate Git trees, and creates only an open draft. No force updates, merges, deployment or CI modifications are performed. The API stores attempts and the verified PR URL. Retry the same CLI command after a transient error. A lost response triggers a lookup by branch, including closed PRs. An interrupted publisher holds a five-minute lease. A moved remote base or mismatched branch marks the request stale. Revalidate against a newly reviewed base. The remote service cannot atomically lock main across PR creation, so the returned PR is also checked.

This design assumes trusted local files, OS accounts and service database. Browser names alone cannot authorize network writes. The interactive publisher is independent of the investigation worker. GitHub REST references include [Git trees](https://docs.github.com/en/rest/git/trees), [references](https://docs.github.com/en/rest/git/refs) and [draft pull requests](https://docs.github.com/en/rest/pulls/pulls).

## Phase 10 · Incident dashboard

From the repository root, run `uv run --project phase1 --locked dii serve --local` and open [the dashboard](http://127.0.0.1:8000/). The prebuilt React/TypeScript UI ships in `web/dist` and uses the same origin as the API. No separate frontend process, CDN or npm installation is required to view it.

1. Select Shop or Invoices. Each fixture supplies its own metric and dates. The alert is recorded, agent calls are simulated and SSE shows actual job events. Team is the dashboard default. Choose the timeout simulation to see a partial result and blocked proposal.
2. Start the investigation. Inspect Data, Code and Interaction, then open the key table, source totals and SQL matrix. For the shop fixture the baseline code effect is zero and the interaction is −€11,000. The pipeline contribution already includes this interaction.
3. Use **Validate correction** on a complete eligible run. Inspect the SQL and AST changes and the actual dbt results. Expand each generated file to download the singular SQL and unit YAML. A second confirmation records the local reviewer's self-declared name, decision, timestamp and proposal hash. Approval unlocks the reviewed diff. Rejection closes that review. Return to the original run to revalidate.
4. Open **Run history** to resume a job or see its saved result. A changed base, project, payload or expired review blocks the diff when the proposal is reopened or downloaded. Publishing requires the additional steps above.

This is a loopback demo without authentication. Reviewer names are labels, not verified identities. For development, run these commands from the repository root with Node 24, Chrome and the native dbt driver available.

~~~powershell
npm --prefix phase1/web ci --ignore-scripts
npm --prefix phase1/web run build
uv run --project phase1 --locked python phase1/check_web.py
~~~

The runner starts separate SQLite databases on private loopback ports for the Offline and Hybrid browser suites. The Hybrid suite uses a fake provider. Both suites must pass without skips. CI installs Playwright Chromium and sets `DII_BROWSER=chromium`. The local default is Chrome. Set `DII_BROWSER=msedge` to test with Edge. On Windows, dbt needs write access to the profile's temporary `.dbt/leases` directory. Rebuild and include the distribution when editing frontend source.

Run the schema and MCP compatibility tests from the repository root.

~~~powershell
Push-Location phase1
uv run --locked python -m unittest tests.test_interop_schemas tests.test_phase13_mcp
Pop-Location
~~~

The tests validate both presets' ODCS v3.1.0 exports and the OpenLineage column lineage facet. An ODCS v3.2.0 fixture exercises the pinned schema before the import adapter is implemented. MCP advertises JSON Schema 2020-12 tools over the supported 2024-11-05 and 2025-03-26 stdio lifecycles.

## Phase 09 · Durable localhost API

From the repository root, start the API and one background worker with a single command.

~~~powershell
uv run --project phase1 --locked dii serve --local
~~~

From inside `phase1`, the equivalent command is `uv run dii serve --local`. Open [the API explorer](http://127.0.0.1:8000/docs) or use the example below. The default DB path is relative to the launching directory. Pass the same absolute `--db` on every start to share state across directories. The project has its own lock and environment to preserve the legacy benchmark freeze. After the initial install, use `uv run --offline --project phase1 --locked dii serve --local`. No keys or Docker are needed. The invoice fixture and proposals also require the native dbt driver described below.

Run this in a second PowerShell terminal. Reuse an operation's key when retrying, and use a new key for each distinct request.

~~~powershell
$api = 'http://127.0.0.1:8000/v1'
$prefix = [guid]::NewGuid().ToString('N')
$incident = Invoke-RestMethod "$api/incidents" -Method Post -ContentType application/json -Headers @{'Idempotency-Key'="$prefix-incident"} -Body '{"preset":"shop"}'
$run = Invoke-RestMethod "$api/incidents/$($incident.incident_id)/runs" -Method Post -ContentType application/json -Headers @{'Idempotency-Key'="$prefix-run"} -Body '{"route":"team"}'
$url = "$api/runs/$($run.run_id)"
curl.exe -N "$url/events"
Invoke-RestMethod $url
Invoke-RestMethod "$url/evidence/affected_keys?limit=3"
~~~

* The server accepts `shop` and `invoices-b01` only. Inputs come from reviewed local fixtures. Offline workers use the Phase 07 simulation. The reported cost is zero. Routes are auto, rules, single and team. Auto uses the Phase 07 default with experimental team routing disabled.
* `Last-Event-ID` or `?after=N` resumes strictly after N. Use `?poll=true&after=N` for JSON. Stop reconnecting on a terminal event. Event IDs are per run. Evidence refs are `source_control`, `version_comparison` and `affected_keys`.
* POST an empty object to a run's `/cancel`, `/replay` or `/proposals` with a fresh Idempotency-Key. Replay checks stored hashes and creates a linked result without executing the provider. Proposal validation runs Phase 08 in scratch space and ends at human review. The proposal's internal run ID identifies its independent validation. The queue item links to the original run via parent_run_id and source_report_hash. POST actor, decision and proposal_hash to `/v1/proposals/{id}/decisions`. GET `/v1/proposals/{id}/patch` requires current approval.
* Cancellation fences writes and preserves history. A running read-only calculation or isolated dbt subprocess may finish in scratch space. It cannot replace a cancelled result. This local demo has no user authentication. Keep it on loopback.

### PostgreSQL and recovery

Use a dedicated empty database with schema creation rights. Provide its connection string in `DII_DATABASE_URL` via the process environment. Run `uv run --project phase1 --locked dii serve --postgres`. Use `--workers 0` for an API-only process and start a second process with the same database flags and `--worker-only`. The built-in worker count is 0–4. PostgreSQL uses row locks with SKIP LOCKED. SQLite uses WAL and short serialized write transactions.

On startup the service applies numbered migrations and initializes the corresponding LangGraph saver. The local database defaults to `runs/service.sqlite` with a sibling `.checkpoints` file. Preserve both. State is checkpointed after evidence collection, offline investigation and verification. A crash inside a stage can repeat that safe stage. Recovery claims expired leases after 15 seconds, with a heartbeat every 5 seconds and at most three claims. Restart a stopped worker to resume. Never point `DII_TEST_POSTGRES` at a shared DB because integration tests claim queued jobs.

## Phase 08 · Review a JOIN correction

From the repository root after Windows setup, use the staged driver in the current shell.

~~~powershell
$env:PATH = "$(Resolve-Path .venv/dii-driver);$env:PATH"
.\.venv\Scripts\python.exe -B phase1/remediation.py shop --output shop-review.json
.\.venv\Scripts\python.exe -B phase1/remediation.py invoices-b01 --output invoice-review.json
~~~

The offline agent uses Phase 07 rules and verified attribution. It accepts only the registered missing-order and duplicate-invoice cases. It restores store_id or completes (source_relation, invoice_id). The reviewed project manifest in `projects/remediation.lock.json` pins the inputs. Review changes to those inputs before updating the manifest. Unsupported layouts and changed inputs stop validation. Incomplete evidence returns manual_review.

The base_sha is the SHA-256 of the LF-normalized incident SQL. The checkout already holds the correct models. The diff targets the broken replay version. The review JSON includes the exact diff, tests, key deltas, projected impact, dbt outcomes and a 24-hour review window. Nothing is published or applied. A future publisher must revalidate the base, expiry and hashes against a separate human approval.

DuckDB 2.0 reads only the declared inputs, detaches the snapshot and locks external access before replay. A separate native dbt process uses its own driver and disposable copies. The historical model supplies the unit oracle. The contract, original regression test, full model rows, current KPI, reintroduced fault, offsetting cents and null date are checked separately. Each dbt leg shares a 120-second subprocess budget.

Local validation is for reviewed demos only. The local process inherits host networking and Windows dbt can require OS lease access. For OS-level isolation use the optional Linux container launcher. Image build needs network access to install dependencies and cache the native driver. Validation runs with no network, no host mounts, a read-only root, two CPUs and 2 GiB RAM. Docker Desktop execution is pending verification.

~~~powershell
.\phase1\sandbox.ps1 -Build -Preset shop
.\phase1\sandbox.ps1 -Preset invoices-b01
~~~

Branch `product/incident-to-test` starts at `ad575f3fab348a0f74af87615f9e0992dd316018`. The legacy engine, evaluator, prompts, freeze, project dependencies and recordings stay intact. The corrected v1.1 reference code is deliberately separate under this directory. It does not replace the live agent CLI.

## Windows

From the repository root, with uv, Python 3.12 and Node available, run:

~~~powershell
.\phase1\check.ps1
~~~

Use `-Quick` to skip the legacy suite, benchmark summary and viewer syntax checks. The first run may download locked dependencies. No LLM keys or paid calls are used. The script installs SQLGlot from a separate hash-pinned requirements file. Running a plain exact uv sync later may remove that extra dependency. Rerunning the script restores it.

Windows dbt 2.0.13 requires writable OS-user `.dbt/leases` even with a temporary profile. Set permissions only for the process account and that directory. For this workstation the script stages the existing dbt DuckDB 1.5.4 ADBC library in the ignored venv as duckdb.dll for the duration of the search path change. This native library is separate from the Python DuckDB package. If it is absent, allow dbt to install its driver before using the restricted child environment. The kit supplies scratch directories and a narrow environment for trusted projects. It is not a container or a runner for arbitrary code.

## Linux / CI

~~~sh
uv sync --locked --python 3.12
uv run --no-sync pytest -q
uv run --no-sync python benchmarks/report.py
node --check viewer/app.js && node --check viewer/data.js
uv pip install --require-hashes -r phase1/requirements.txt
.venv/bin/python phase1/verify_case_004.py .
.venv/bin/python phase1/shop_replay.py
.venv/bin/python phase1/contract_attribution.py demo/case_004 --lock phase1/projects/case_004.lock.json --summary
uv sync --project phase1 --locked --python 3.12
(cd phase1 && .venv/bin/python -m unittest discover -s tests -v)
~~~

## What this proves

- The frozen v2 release has 119 tests. CI checks the pinned release separately from the branch. The current branch still retains all the frozen files.
- The shop proof reads the DuckDB snapshot, compares both SQL versions, checks the approved join change and reconstructs source totals and failing keys. The dbt integration test verifies the singular test shipped in `dbt_project/tests`, using separate project and snapshot copies for each scenario.
- The broken JOIN returns 60 missing orders and −1,100,000 cents. The corrected JOIN returns zero failures. Adding one cent to one order and subtracting one cent from another on the same day returns two amount mismatches with a net change of zero. The integration checks the dbt result and the stored failure rows in each scenario.
- Newly built manifests include the singular test as a child of the shop model. The checked-in demo manifest retains the lineage used by the recorded replay.
- The shop proof only supports the declared two-period shop contract. It requires independently constructed inputs. The server must never accept ReplayProof from clients or agents. The proof uses local role labels, not globally resolvable evidence IDs. Production run binding and the existing claims evaluator remain integration work.
- The candidate flag does not authorize publishing. There is no publishing action in this phase. The kit budget is in-process only. Native invoice integration, minimal fixture replay, shared worker reservations and PR approval are later tasks.
- See [the corrected plan](IMPLEMENTATION-PLAN.md). The workflow has not yet been executed on GitHub Actions.

## Export the dbt evidence

On Windows, run the checks above once to set up SQLGlot and stage the native DuckDB driver. From the repository root, add that driver directory to the current session's PATH if you need it and run the standalone check.

~~~powershell
if (Test-Path .venv/dii-driver/duckdb.dll) {
    $env:PATH = "$(Join-Path $PWD '.venv/dii-driver');$env:PATH"
}
.venv/Scripts/python.exe phase1/dbt_regression.py --output phase2-evidence.json
~~~

On Linux, use `.venv/bin/python` after completing the setup above. The JSON includes the dbt test identifier, status, failure count, amounts, failure reasons, and the snapshot and test SQL hashes. All mutations run in temporary copies of the synthetic demo.

## Replay a locked incident

`projects/shop.json` declares the business key, date, integer amount, timezone, eligible input and source controls. The attribution command reads the reviewed shop lock, verifies the case, snapshot, both model versions, downstream KPI SQL, manifest and run results, then executes both model versions against a read-only copy of the same snapshot. Use a new output path to keep earlier reports.

~~~powershell
.venv/Scripts/python.exe phase1/contract_attribution.py demo/case_004 --lock phase1/projects/case_004.lock.json --output case-004-attribution.json
~~~

The report includes the four KPI values, the explicit publication policy, changes by business key, confirmed effects and the unexplained balance. A source change is confirmed only when the independent amount and order count agree with the eligible staging input for both periods, using records available by the alert cutoff. The demo's dbt artifacts were generated after the alert as part of the reconstruction. The report records that distinction and checks the raw load timestamps separately.

The shop fixture verifies −700,000 cents from the source and −1,100,000 cents from the model change. An independent synthetic fixture verifies that publication history changes the attribution even on the same four replay values.

| Published series | Observed delta | Input effect | Code effect |
|---|---:|---:|---:|
| Old baseline and new current | 0 | −10 | +10 |
| Both days republished with new SQL | −20 | −10 | −10 |

With an absent period the report abstains. A published numeric zero is recorded as zero. A missing, late or mismatched source total leaves its part unassigned. A contract mismatch or changed input hash fails the command before issuing a report.

For a new trusted fixture, supply its case directory, `--spec` and `--metric-sql`, then use `--write-lock <new-file> --mode <publication-mode>` before review and replay. Text inputs are hashed with normalized line endings and the DuckDB file is hashed byte for byte. The lock checks integrity against the reviewer's copy. It does not authenticate the publisher. Both the lock and the fixture directory are trusted local inputs.

This command handles a single changed model and a fixed additive daily downstream KPI. It supports the declared `ref()` subset for trusted local SQL and works independently of the live agents.

## Independent invoice project

`projects/invoices/dbt` has its own dbt project, profile, source definitions, models, metric and singular test. Its JSON contract declares `(source_relation, invoice_id)` as the business key. Settlement enrichment aggregates valid payments at this exact grain before the JOIN. Posted invoices with no settled payments remain in the metric, void invoices are excluded and pending payments are excluded from the payment summary.

After running the Windows or Linux setup above, run the invoice demonstration from the repository root. On Windows, use the staged driver in your current PATH as shown for the shop report.

~~~powershell
if (Test-Path .venv/dii-driver/duckdb.dll) {
    $env:PATH = "$(Join-Path $PWD '.venv/dii-driver');$env:PATH"
}
.venv/Scripts/python.exe phase1/invoice_demo.py --output invoice-evidence.json
~~~

The CLI accepts repeated `--scenario` options to run selected fixtures. Each version is built from fresh synthetic data in a temporary directory. The incident version sends the dbt artifacts and locked snapshot through the same analysis entry point as the shop project. Both versions run the native singular test and capture its stored audit rows, the payment summary fields and the realized daily KPI.

| Fixture | What the independent oracle expects |
|---|---|
| B01 | Two sources use INV-42. The invoice-ID-only JOIN reports 41,500 cents for the current period. The composite JOIN reports 22,000 cents. The difference is 19,500 cents, separately from the 12,000-cent increase already visible at the source. |
| B02 | Two legitimate settled payments sum to 5,000 cents on one invoice row. A pending payment does not enter that sum. An unpaid invoice remains, and a void invoice is absent. Both SQL versions preserve the invoice grain for this input. |
| B03 | An invoice is already duplicated at staging. Both JOIN versions fail the grain test and produce the same KPI. The report identifies the first observed contract violation and leaves the total delta unassigned because source control and staging disagree. |

The integration tests also check that the SQL AST guard accepts the declared composite predicate and that the invoice analyzer rejects payment input captured after the alert. The generated examples use no production data.

## Test generation and runtime guards

`test_generator.py` generates regression tests and validates them with dbt. Its presets cover the shop and invoice contracts. Use `--help` to see the available inputs and export options. `runtime_guards.py` validates finding JSON, reserves tokens before dispatch, checks evidence visibility and records timeouts or late responses.

## Compare single and team on the same incident

~~~powershell
.venv/Scripts/python.exe phase1/investigation_demo.py --output investigation-comparison.json --trace-output investigation-otlp.json
.venv/Scripts/python.exe phase1/investigation_demo.py --mode team --timeout-worker pipeline --output investigation-timeout.json
~~~

The comparison forces rules, single and team against the same case, contract and snapshot hashes. Each draw uses simulated workers with the same deterministic verifier. Single uses one role and does two sequential submissions. The team runs Data and Pipeline concurrently, gives each worker only its own initial evidence, and joins their findings in a deterministic order. The Pipeline worker can receive the source evidence only through an explicit handoff. One targeted recheck is available if a previous Pipeline finding establishes that the row-level evidence is needed.

The automatic route uses rules for resolved source-only cases. A mixed case uses single by default. `--enable-team` allows local experiments with automatic team routing where two independent hypotheses are available. The comparison's explicit team mode exercises the graph regardless of the automatic rollout setting.

The output contains the run report and an `otlp` object encoded as [OTLP trace JSON](https://opentelemetry.io/docs/specs/otlp/). The worker spans have GenAI operation and agent attributes. Router choices, simulated status and handoff IDs use project attributes. In the successful comparison all routes confirm −700,000 cents from source and −1,100,000 cents from the JOIN. With the injected Pipeline timeout, the team keeps the source effect and reports −1,100,000 cents unexplained. This exercises the real orchestration graph with simulated provider responses. It provides no live provider quality or latency comparison.
