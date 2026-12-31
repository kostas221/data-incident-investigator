# Phase 12 evaluation protocol v2

From phase1 with the project's pinned environment and dbt driver on PATH, run

```powershell
.venv/Scripts/python -B -m quality.snapshots
.venv/Scripts/python -B -m quality.run_eval --json-output quality/report.json --md-output quality/REPORT.md
.venv/Scripts/python -B -m quality.check_fixes
```

No provider or network credentials are required. The runner also builds missing
fixtures. Each folder in runs/evaluation-v2 contains a DuckDB snapshot, raw dbt
artifacts, project contract, metric, before/after SQL, simulated alert and input
lock. Existing folders are verified on evaluation. Move the folder aside to
force a clean build. Input fingerprints pin the contract, SQL, logical data,
dbt version and alert separately from per-build file locks and invocation IDs.

## Scope

V2 replaces v1's constructed reports. The cohorts and scores are not comparable.
The 16 incidents are small synthetic fixtures executed with dbt. No production
records are used. The four routes share deterministic attribution and the
simulated provider. These are regression checks. S06 informed a correction to
zero-cent accounting, so this set must not be presented as unseen validation.
Reserve fresh cases before making model comparisons.

## Grading

Each labels.v2.json entry lists category, verdict, source cents, pipeline cents,
residual cents, required proposal, usable source evidence and the affected
keys with reasons. Null means no accepted effect. Zero means an observed
violation with no net monetary effect. Composite keys use ledger/invoice.
Labels were specified separately from analyzer outputs. The runner grades
the policy decision, verdict, effects, residual and evidence references, plus
the analyzer's affected keys. Workers do not generate those keys. Change the
protocol version and review the pinned hashes before changing the cohort.

For S03, 1000 cents falls to 800 in the ledger. Two missing orders cost 100
and 200, leaving 500. Repair restores 800. For I08, republishing adds 300
to the baseline and 500 to the current period. The net code effect is +200
and source change is -100. A simple current-period fix is ineligible.

check_fixes independently replays the rules route, then runs the actual dbt
sandbox on each proposal. It verifies the full rows, KPI change, failing keys,
existing regression tests and reintroduced failure. fixes.json links each
result to the physical snapshot used in report.json. No patch is published.
