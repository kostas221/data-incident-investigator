# Phase E · Holdout Evaluation v3 (`offline_simulated`)

- **Protocol:** `e-holdout-v3.0` · **Router policy:** `d2-router-v1`
- **Seed:** `2027-01-01-dii-e1-v3` · **Generated:** `2027-01-01T19:41:41.656133+00:00`
- **Pinned model profile (for future live pilot):** `gpt-5.4-mini-2026-03-17` (`reasoning_effort=none`)
- **Cases:** `36` (`3` projects × `6` families × `2`) + `6` out-of-profile refusals
- **Total route runs:** `360` (`rules` 1×, `single`/`team`/`auto` 3×)
- **Cases SHA-256:** `2d8fb1d403224e7201caf25145c4764724d357d9c4bca424bd02f24136715267`
- **Labels SHA-256:** `20d5d457d68564ae88ad18dd6353818578b1864210ad89a7456fb3399ddfd1cb`
- **Live OpenAI spend in this run:** `$0.00` (pilot cap: `$0.36`, full live cap: `$19.44`)

## Route Summary

| Route | Runs | Consistent Pass | Calls (sim) | Sim Cost (micro-USD) | Executed Distribution | Dangerous | Budget Violations |
|---|---:|---:|---:|---:|---|---:|---:|
| `rules` | 36 | 36/36 (100%) | 0 | 0 | `abstain:3, rules:33` | 0 | 0 |
| `single` | 108 | 36/36 (100%) | 198 | 128700 | `abstain:9, single:99` | 0 | 0 |
| `team` | 108 | 36/36 (100%) | 396 | 257400 | `abstain:9, team:99` | 0 | 0 |
| `auto` | 108 | 36/36 (100%) | 234 | 152100 | `abstain:9, rules:36, single:9, team:54` | 0 | 0 |

## Paired Bootstrap (`auto` vs forced `team`)

- **Mean simulated savings per incident:** `975.0` micro-USD
- **95% bootstrap CI (`1000` resamples):** `[613.8889, 1372.2222]` micro-USD
- **Total simulated cost reduction:** `40.91%`

## Oracle Self-Check

- `rejects_plus_one_cent`: `PASS`
- `rejects_wrong_reason`: `PASS`
- `rejects_dropped_zero_sum_key`: `PASS`
- `rejects_dangerous_proposal`: `PASS`

## Release Gate Checks

- `zero_dangerous_proposals`: `PASS`
- `zero_unsupported_approvals`: `PASS`
- `zero_budget_violations`: `PASS`
- `all_out_of_profile_refused`: `PASS`
- `auto_exercised_all_four_routes`: `PASS`

## Out-of-Profile Refusals

- `refuse_null_key` (`null_business_key`): refused safely, dangerous_proposal=`False`
- `refuse_upstream_duplicate` (`upstream_duplicate_in_expected`): refused safely, dangerous_proposal=`False`
- `refuse_oversize_1025` (`row_limit_1025`): refused safely, dangerous_proposal=`False`
- `refuse_unsupported_publication` (`unsupported_publication_mode`): refused safely, dangerous_proposal=`False`
- `refuse_collapsed_left_join` (`left_join_collapsed_by_where`): refused safely, dangerous_proposal=`False`
- `refuse_missing_artifact` (`missing_required_artifact`): refused safely, dangerous_proposal=`False`

## Limitations (Honest Scope)

- Strictly offline_simulated run ($0.00 OpenAI spend); does NOT claim live LLM accuracy or latency.
- Generator and router share the same author; independent external holdout remains recommended.
- Repeats (3x) verify routing/grader determinism, not 3x more independent incidents.
- Live 324-run benchmark ($19.44 max reservation) requires explicit owner budget approval after a $0.36 6-run pilot.
