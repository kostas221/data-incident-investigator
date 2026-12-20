window.DII_VIEWER_DATA = {
  "generated_from": "sanitized recorded runs (no private chain-of-thought, no API keys)",
  "runs": [
    {
      "id": "case_004_team_recheck",
      "label": "case_004 · Dynamic Team (Live Recheck!)",
      "tag": "live",
      "category": "Success · Genuine Dynamic Recheck",
      "description": "Real model-triggered Round 2 recheck: Orchestrator started with Data worker only (Round 1), saw F1.data join loss, then dynamically dispatched Pipeline worker (triggered_by: [F1.data]) to confirm the deployment caused it.",
      "run_dir": "evals/dev_full_20261219/runs/case_004/team_dynamic/a1",
      "case_id": "case_004",
      "architecture": "team_dynamic",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 8200000,
        "delta_cents": -1800000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "int_orders_with_store",
          "deployed_at": "2026-11-30T15:10:00+02:00",
          "sql_before": "sql/before/int_orders_with_store.sql",
          "sql_after": "sql/after/int_orders_with_store.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 2,
      "turns": {
        "orchestrator": 3,
        "data": 2,
        "pipeline": 2
      },
      "usage": {
        "input_tokens": 21,
        "output_tokens": 2979,
        "cache_read_input_tokens": 9954,
        "cache_creation_input_tokens": 6804,
        "total_tokens": 19758,
        "cost_usd": 0.007636,
        "unpriced_calls": 0,
        "calls": 7,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "The source-control total fell while matching the loaded total in both periods, so there is no measured load loss. The alert decline is accounted for by the source-level change and the deployed join-condition change. The join change is unchanged on baseline data but removes current-period rows; the join inspection reports no duplicated cents. No separate same-data effect at fct_daily_revenue is established: its before/after comparisons are unavailable, although the model is downstream of int_orders_with_store. The candidate store_id key would retain the dropped rows, but whether that key is semantically intended remains open. No residual alert change remains unexplained by the measured source and join effects.",
      "trace": [
        {
          "seq": 1,
          "elapsed_s": 2.361,
          "round": 1,
          "actor": "orchestrator",
          "event": "assign",
          "tasks": [
            {
              "task_id": "T1.data",
              "round": 1,
              "worker": "data",
              "question": "For case_004, compare source_control.daily_totals with loaded totals for both 2026-11-23 and 2026-11-30 (include exact missing observations if any), and inspect the orders↔stores join at int_orders_with_store for both periods, including dropped rows/candidate-key evidence and duplicated_cents. Determine which effects explain a non-zero part of the alert.",
              "triggered_by": []
            }
          ],
          "reason": "Need independently quantify source/load movement and test suspected join effects for both alert periods, as required by the report contract.",
          "triggered_by": []
        },
        {
          "seq": 2,
          "elapsed_s": 7.904,
          "round": 1,
          "actor": "data",
          "event": "finding",
          "finding_id": "F1.data",
          "status": "ok",
          "evidence_ids": [
            "ev_b03b212dc75a298e",
            "ev_01745a4b63a19147",
            "ev_1aa655df5afc6352",
            "ev_d6dfde0327cd858e",
            "ev_82cbe1b3eb096006",
            "ev_b7fa196bfa58c18a"
          ],
          "open_question": "These checks do not establish why the source-control total itself was 700,000 cents lower on 2026-11-30, or which join key is semantically intended; store_id is only reported as a candidate that would retain the dropped rows."
        },
        {
          "seq": 3,
          "elapsed_s": 11.034,
          "round": 2,
          "actor": "orchestrator",
          "event": "recheck",
          "tasks": [
            {
              "task_id": "T2.pipeline",
              "round": 2,
              "worker": "pipeline",
              "question": "Finding F1.data shows the current join drops 60 rows / 1,100,000 cents that store_id would retain, with no baseline drops. Resolve whether the deployment changed the int_orders_with_store join condition and whether the before/after model versions on the same data show this loss in both alert periods. Also inspect whether fct_daily_revenue has any additional same-data change. Return evidence qualifying for pipeline_join_change or pipeline_change only if supported.",
              "triggered_by": [
                "F1.data"
              ]
            }
          ],
          "reason": "F1.data identifies a current-only join loss but does not establish whether the deployment caused it; this decides whether the loss can be attributed to a pipeline change.",
          "triggered_by": [
            "F1.data"
          ]
        },
        {
          "seq": 4,
          "elapsed_s": 17.718,
          "round": 2,
          "actor": "pipeline",
          "event": "finding",
          "finding_id": "F2.pipeline",
          "status": "ok",
          "evidence_ids": [
            "ev_ddb756d4b298c46c",
            "ev_009c0cbe478f92bf",
            "ev_fb229e77028eba68",
            "ev_bceef0dfcc0bd2ae",
            "ev_580b99d77fa10780",
            "ev_e6b7fc9904658e6c",
            "ev_56994c962485d41e"
          ],
          "open_question": "Whether fct_daily_revenue has any additional same-data effect cannot be determined because no deployment or before/after SQL comparison exists for that model in this case."
        },
        {
          "seq": 5,
          "elapsed_s": 21.27,
          "round": 2,
          "actor": "orchestrator",
          "event": "submit",
          "claims": 2
        }
      ],
      "findings": [
        {
          "finding_id": "F1.data",
          "worker": "data",
          "round": 1,
          "question": "For case_004, compare source_control.daily_totals with loaded totals for both 2026-11-23 and 2026-11-30 (include exact missing observations if any), and inspect the orders↔stores join at int_orders_with_store for both periods, including dropped rows/candidate-key evidence and duplicated_cents. Determine which effects explain a non-zero part of the alert.",
          "status": "ok",
          "finding": "For 2026-11-23, source control and loaded totals both equal 10,000,000 cents (gap 0; 400 loaded rows); the join kept all 400 rows and 10,000,000 cents, with no dropped or duplicated rows/cents. For 2026-11-30, source control and loaded totals both equal 9,300,000 cents (gap 0; 388 loaded rows). Thus the source/loaded totals fell 700,000 cents versus baseline, accounting for a non-zero part of the alert. The join then reduced the current-period total from 9,300,000 to 8,200,000 cents: 60 rows / 1,100,000 cents dropped, with 0 duplicated rows and 0 duplicated cents. The drop explains a further non-zero part of the alert; using candidate key store_id would have kept 1,100,000 cents of the dropped rows, while store_code would have kept 0. The dropped-row sample is o0000805 through o0000814. Overall the measured alert decline is 1,800,000 cents: 700,000 cents lower at loaded/source-control totals and 1,100,000 cents lost at the join. No observations were missing.",
          "open_question": "These checks do not establish why the source-control total itself was 700,000 cents lower on 2026-11-30, or which join key is semantically intended; store_id is only reported as a candidate that would retain the dropped rows.",
          "evidence_ids": [
            "ev_b03b212dc75a298e",
            "ev_01745a4b63a19147",
            "ev_1aa655df5afc6352",
            "ev_d6dfde0327cd858e",
            "ev_82cbe1b3eb096006",
            "ev_b7fa196bfa58c18a"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "compare_metric",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_b03b212dc75a298e",
                "ev_01745a4b63a19147"
              ]
            },
            {
              "tool": "check_source_totals",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_1aa655df5afc6352",
                "ev_d6dfde0327cd858e"
              ]
            },
            {
              "tool": "inspect_join",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_82cbe1b3eb096006",
                "ev_b7fa196bfa58c18a"
              ]
            }
          ],
          "turns": 2
        },
        {
          "finding_id": "F2.pipeline",
          "worker": "pipeline",
          "round": 2,
          "question": "Finding F1.data shows the current join drops 60 rows / 1,100,000 cents that store_id would retain, with no baseline drops. Resolve whether the deployment changed the int_orders_with_store join condition and whether the before/after model versions on the same data show this loss in both alert periods. Also inspect whether fct_daily_revenue has any additional same-data change. Return evidence qualifying for pipeline_join_change or pipeline_change only if supported.",
          "status": "ok",
          "finding": "pipeline_join_change is supported: the int_orders_with_store deployment at 2026-11-30 15:10 +02:00 changed only the join condition from o.store_id = s.store_id to o.store_code = s.store_code (ev_ddb756d4b298c46c). On same-data comparison, 2026-11-23 is unchanged at 400 rows / 10,000,000 cents before and after (0 effect); 2026-11-30 changes from 388 rows / 9,300,000 cents before to 328 rows / 8,200,000 cents after, a loss of 60 rows / 1,100,000 cents (ev_009c0cbe478f92bf, ev_fb229e77028eba68). Thus this join loss appears in the current alert period, not both periods. No additional same-data change in fct_daily_revenue is established: there is no fct_daily_revenue deployment in this case, and before/after comparisons are no_data (ev_bceef0dfcc0bd2ae, ev_580b99d77fa10780, ev_e6b7fc9904658e6c). The lineage/run evidence shows fct_daily_revenue downstream of int_orders_with_store and a successful run, but does not provide a before/after fct comparison (ev_56994c962485d41e).",
          "open_question": "Whether fct_daily_revenue has any additional same-data effect cannot be determined because no deployment or before/after SQL comparison exists for that model in this case.",
          "evidence_ids": [
            "ev_ddb756d4b298c46c",
            "ev_009c0cbe478f92bf",
            "ev_fb229e77028eba68",
            "ev_bceef0dfcc0bd2ae",
            "ev_580b99d77fa10780",
            "ev_e6b7fc9904658e6c",
            "ev_56994c962485d41e"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "get_model_diff",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_ddb756d4b298c46c"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_009c0cbe478f92bf",
                "ev_fb229e77028eba68"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_bceef0dfcc0bd2ae"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "fct_daily_revenue",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_580b99d77fa10780",
                "ev_e6b7fc9904658e6c"
              ]
            },
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_fbbd364984146e6b"
              ]
            },
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_56994c962485d41e"
              ]
            }
          ],
          "turns": 2
        }
      ],
      "evidence": {
        "ev_009c0cbe478f92bf": {
          "evidence_id": "ev_009c0cbe478f92bf",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 10000000,
            "after_rows": 400,
            "effect_cents": 0
          }
        },
        "ev_01745a4b63a19147": {
          "evidence_id": "ev_01745a4b63a19147",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 9300000,
                "rows": 388
              },
              "int_orders_with_store": {
                "cents": 8200000,
                "rows": 328
              },
              "fct_daily_revenue": {
                "cents": 8200000,
                "rows": 1
              }
            }
          }
        },
        "ev_1aa655df5afc6352": {
          "evidence_id": "ev_1aa655df5afc6352",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_56994c962485d41e": {
          "evidence_id": "ev_56994c962485d41e",
          "kind": "lineage",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.fct_daily_revenue",
            "relation_name": "\"snapshot\".\"main\".\"fct_daily_revenue\"",
            "materialized": "table",
            "checksum": "561081ede6ce00263c1b9e844fcd812ffc3565dcf511f5d0c6c77fd015b5cddd",
            "parents": [
              "model.dii.int_orders_with_store"
            ],
            "upstream": [
              "model.dii.int_orders_with_store",
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [],
            "downstream": [],
            "run": {
              "invocation_id": "01a232ef-d169-7662-8377-5f9e286a623f",
              "generated_at": "2026-12-01T18:48:28.838405600Z",
              "status": "success",
              "execution_time_s": 0.0240596,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 2,
            "deployment": null
          }
        },
        "ev_580b99d77fa10780": {
          "evidence_id": "ev_580b99d77fa10780",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-23",
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case (no before/after SQL)"
          ],
          "error": null,
          "result": {}
        },
        "ev_82cbe1b3eb096006": {
          "evidence_id": "ev_82cbe1b3eb096006",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_b03b212dc75a298e": {
          "evidence_id": "ev_b03b212dc75a298e",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10000000,
                "rows": 400
              },
              "fct_daily_revenue": {
                "cents": 10000000,
                "rows": 1
              }
            }
          }
        },
        "ev_b7fa196bfa58c18a": {
          "evidence_id": "ev_b7fa196bfa58c18a",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 9300000,
            "upstream_rows": 388,
            "downstream_cents": 8200000,
            "downstream_rows": 328,
            "dropped_count": 60,
            "dropped_cents": 1100000,
            "kept_by_key_cents": {
              "store_id": 1100000,
              "store_code": 0
            },
            "dropped_sample": [
              "o0000805",
              "o0000806",
              "o0000807",
              "o0000808",
              "o0000809",
              "o0000810",
              "o0000811",
              "o0000812",
              "o0000813",
              "o0000814"
            ],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_bceef0dfcc0bd2ae": {
          "evidence_id": "ev_bceef0dfcc0bd2ae",
          "kind": "model_diff",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case"
          ],
          "error": null,
          "result": {}
        },
        "ev_d6dfde0327cd858e": {
          "evidence_id": "ev_d6dfde0327cd858e",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 9300000,
            "loaded_cents": 9300000,
            "loaded_rows": 388,
            "gap_cents": 0
          }
        },
        "ev_ddb756d4b298c46c": {
          "evidence_id": "ev_ddb756d4b298c46c",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T15:10:00+02:00",
            "changed_lines": [
              "- on o.store_id = s.store_id",
              "+ on o.store_code = s.store_code"
            ],
            "join_only": true,
            "unified_diff": "--- before\n+++ after\n@@ -7,4 +7,4 @@\n     s.region\r\n from {{ ref('stg_orders') }} as o\r\n inner join {{ ref('stg_stores') }} as s\r\n-    on o.store_id = s.store_id\r\n+    on o.store_code = s.store_code\r\n"
          }
        },
        "ev_e6b7fc9904658e6c": {
          "evidence_id": "ev_e6b7fc9904658e6c",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-30",
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case (no before/after SQL)"
          ],
          "error": null,
          "result": {}
        },
        "ev_fb229e77028eba68": {
          "evidence_id": "ev_fb229e77028eba68",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 9300000,
            "before_rows": 388,
            "after_cents": 8200000,
            "after_rows": 328,
            "effect_cents": -1100000
          }
        },
        "ev_fbbd364984146e6b": {
          "evidence_id": "ev_fbbd364984146e6b",
          "kind": "lineage",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.int_orders_with_store",
            "relation_name": "\"snapshot\".\"main\".\"int_orders_with_store\"",
            "materialized": "table",
            "checksum": "422372b85f772798340bbb4eb4fb1a1ae15c40c3d87baaff67b5166c3d23b469",
            "parents": [
              "model.dii.stg_orders",
              "model.dii.stg_stores"
            ],
            "upstream": [
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [
              "model.dii.fct_daily_revenue"
            ],
            "downstream": [
              "model.dii.fct_daily_revenue"
            ],
            "run": {
              "invocation_id": "01a232ef-d169-7662-8377-5f9e286a623f",
              "generated_at": "2026-12-01T18:48:28.838405600Z",
              "status": "success",
              "execution_time_s": 0.0422266,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 728,
            "deployment": {
              "model": "int_orders_with_store",
              "deployed_at": "2026-11-30T15:10:00+02:00",
              "sql_before": "sql/before/int_orders_with_store.sql",
              "sql_after": "sql/after/int_orders_with_store.sql"
            }
          }
        }
      },
      "evaluation": {
        "status": "fully_explained",
        "delta_cents": -1800000,
        "explained_cents": -1800000,
        "unexplained_cents": 0,
        "verdicts": [
          {
            "accepted": true,
            "reason": "independent_source_totals",
            "claim": {
              "claim_type": "source_change",
              "stage": "source",
              "amount_cents": -700000,
              "evidence_ids": [
                "ev_1aa655df5afc6352",
                "ev_d6dfde0327cd858e"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          },
          {
            "accepted": true,
            "reason": "isolated_join_key_change",
            "claim": {
              "claim_type": "pipeline_join_change",
              "stage": "int_orders_with_store",
              "amount_cents": -1100000,
              "evidence_ids": [
                "ev_ddb756d4b298c46c",
                "ev_009c0cbe478f92bf",
                "ev_fb229e77028eba68"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          }
        ]
      },
      "grade": {
        "case_id": "case_004",
        "success": true,
        "diagnosis_correct": true,
        "evidence_sufficient": true,
        "amount_error_cents": 0,
        "unexplained_cents": 0,
        "expected_unexplained_cents": 0,
        "missing_named": [],
        "accepted": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "expected": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "rejected_claims": 0
      }
    },
    {
      "id": "case_004_team_live",
      "label": "case_004 · Dynamic Team (Parallel Round 1)",
      "tag": "live",
      "category": "Success · Multi-Agent Parallel",
      "description": "Two simultaneous causes: pipeline JOIN key change (-EUR 11,000) and real source drop (-EUR 7,000). Both workers ran in parallel in Round 1.",
      "run_dir": "evals/pilot_20261219/runs/case_004/team_dynamic/a1",
      "case_id": "case_004",
      "architecture": "team_dynamic",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 8200000,
        "delta_cents": -1800000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "int_orders_with_store",
          "deployed_at": "2026-11-30T15:10:00+02:00",
          "sql_before": "sql/before/int_orders_with_store.sql",
          "sql_after": "sql/after/int_orders_with_store.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 1,
      "turns": {
        "orchestrator": 2,
        "data": 2,
        "pipeline": 3
      },
      "usage": {
        "input_tokens": 21,
        "output_tokens": 2206,
        "cache_read_input_tokens": 7001,
        "cache_creation_input_tokens": 6521,
        "total_tokens": 15749,
        "cost_usd": 0.005766,
        "unpriced_calls": 0,
        "calls": 7,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "Source control totals declined between the two periods, and loaded totals matched the controls in each period, so the measured source change explains part of the alert and there is no measured load loss. The deployed join-only change is confirmed by same-data comparisons: it had no effect on the baseline period and reduced the current-period result; it explains the remaining decline. The current-period join inspection independently shows dropped rows, no duplicated rows, and that store_id would have retained their value. No join-duplication claim is made. The recorded successful dbt run occurred after the alert's observed_at time, so these findings establish the version effect but do not establish that this later run produced the value seen at alert time. The cited source and join changes together account for the full reported delta; nothing remains unexplained by these measured effects.",
      "trace": [
        {
          "seq": 1,
          "elapsed_s": 2.542,
          "round": 1,
          "actor": "orchestrator",
          "event": "assign",
          "tasks": [
            {
              "task_id": "T1.data",
              "round": 1,
              "worker": "data",
              "question": "For case_004, compare source_control.daily_totals with loaded totals for both 2026-11-23 and 2026-11-30, and inspect the join in int_orders_with_store for both periods. Report exact evidence_ids, whether source-vs-loaded differs, and whether rows are dropped or duplicated (including candidate-key evidence).",
              "triggered_by": []
            },
            {
              "task_id": "T1.pipeline",
              "round": 1,
              "worker": "pipeline",
              "question": "For case_004, investigate int_orders_with_store and downstream fct_daily_revenue: retrieve SQL diff and compare model versions on the same data for both alert periods, especially whether the deployed join change alters results. Report evidence_ids and what is/isn't established.",
              "triggered_by": []
            }
          ],
          "reason": "Need decompose the alert into source/load effects and the suspected deployed join/pipeline effect across both periods.",
          "triggered_by": []
        },
        {
          "seq": 2,
          "elapsed_s": 6.996,
          "round": 1,
          "actor": "data",
          "event": "finding",
          "finding_id": "F1.data",
          "status": "ok",
          "evidence_ids": [
            "ev_1aa655df5afc6352",
            "ev_d6dfde0327cd858e",
            "ev_82cbe1b3eb096006",
            "ev_b7fa196bfa58c18a"
          ],
          "open_question": "The tool gives a sample, not the full list of dropped order IDs; it does not establish why the join key behaved this way beyond the candidate-key retention figures."
        },
        {
          "seq": 3,
          "elapsed_s": 11.281,
          "round": 1,
          "actor": "pipeline",
          "event": "finding",
          "finding_id": "F1.pipeline",
          "status": "ok",
          "evidence_ids": [
            "ev_ddb756d4b298c46c",
            "ev_009c0cbe478f92bf",
            "ev_fb229e77028eba68",
            "ev_fbbd364984146e6b"
          ],
          "open_question": "The evidence does not establish what caused the remaining 700,000-cent difference between the baseline and the 2026-11-30 before-version result, or whether the recorded 2026-12-01 18:48 UTC dbt run produced the dashboard value observed at 05:00 UTC."
        },
        {
          "seq": 4,
          "elapsed_s": 14.726,
          "round": 1,
          "actor": "orchestrator",
          "event": "submit",
          "claims": 2
        }
      ],
      "findings": [
        {
          "finding_id": "F1.data",
          "worker": "data",
          "round": 1,
          "question": "For case_004, compare source_control.daily_totals with loaded totals for both 2026-11-23 and 2026-11-30, and inspect the join in int_orders_with_store for both periods. Report exact evidence_ids, whether source-vs-loaded differs, and whether rows are dropped or duplicated (including candidate-key evidence).",
          "status": "ok",
          "finding": "Source control and loaded totals agree in both periods: 2026-11-23 control=10,000,000 cents and loaded=10,000,000 cents (gap 0; 400 loaded rows); 2026-11-30 control=9,300,000 cents and loaded=9,300,000 cents (gap 0; 388 loaded rows). Thus no source-vs-loaded difference was measured. For int_orders_with_store on 2026-11-23, upstream and downstream both total 10,000,000 cents across 400 rows: no dropped or duplicated rows. On 2026-11-30, upstream was 9,300,000 cents/388 rows and downstream was 8,200,000 cents/328 rows: 60 rows worth 1,100,000 cents were dropped, with no duplicated rows. Candidate join-key evidence says store_id would have kept 1,100,000 cents of the dropped amount, while store_code would have kept 0 cents. The sampled dropped order IDs were o0000805–o0000814.",
          "open_question": "The tool gives a sample, not the full list of dropped order IDs; it does not establish why the join key behaved this way beyond the candidate-key retention figures.",
          "evidence_ids": [
            "ev_1aa655df5afc6352",
            "ev_d6dfde0327cd858e",
            "ev_82cbe1b3eb096006",
            "ev_b7fa196bfa58c18a"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "check_source_totals",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_1aa655df5afc6352",
                "ev_d6dfde0327cd858e"
              ]
            },
            {
              "tool": "inspect_join",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_82cbe1b3eb096006",
                "ev_b7fa196bfa58c18a"
              ]
            }
          ],
          "turns": 2
        },
        {
          "finding_id": "F1.pipeline",
          "worker": "pipeline",
          "round": 1,
          "question": "For case_004, investigate int_orders_with_store and downstream fct_daily_revenue: retrieve SQL diff and compare model versions on the same data for both alert periods, especially whether the deployed join change alters results. Report evidence_ids and what is/isn't established.",
          "status": "ok",
          "finding": "For int_orders_with_store, the deployed SQL change at 2026-11-30 15:10 +02:00 is join-only: `o.store_id = s.store_id` changed to `o.store_code = s.store_code` (ev_ddb756d4b298c46c). On the same data for 2026-11-23, before and after are identical: 10,000,000 cents and 400 rows (effect 0; ev_009c0cbe478f92bf). For 2026-11-30, before is 9,300,000 cents / 388 rows and after is 8,200,000 cents / 328 rows: the change reduces the result by 1,100,000 cents and 60 rows (ev_fb229e77028eba68). Thus the deployed join change explains a measured 1,100,000 cents of the alert's 1,800,000-cent decline; the current-period before-version result is already 700,000 cents below the 10,000,000-cent baseline, which this version comparison does not explain. Lineage confirms int_orders_with_store feeds fct_daily_revenue; the recorded successful dbt run was generated 2026-12-01 18:48:28 UTC (ev_fbbd364984146e6b).",
          "open_question": "The evidence does not establish what caused the remaining 700,000-cent difference between the baseline and the 2026-11-30 before-version result, or whether the recorded 2026-12-01 18:48 UTC dbt run produced the dashboard value observed at 05:00 UTC.",
          "evidence_ids": [
            "ev_ddb756d4b298c46c",
            "ev_009c0cbe478f92bf",
            "ev_fb229e77028eba68",
            "ev_fbbd364984146e6b"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "get_model_diff",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_ddb756d4b298c46c"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_009c0cbe478f92bf",
                "ev_fb229e77028eba68"
              ]
            },
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_fbbd364984146e6b"
              ]
            }
          ],
          "turns": 3
        }
      ],
      "evidence": {
        "ev_009c0cbe478f92bf": {
          "evidence_id": "ev_009c0cbe478f92bf",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 10000000,
            "after_rows": 400,
            "effect_cents": 0
          }
        },
        "ev_1aa655df5afc6352": {
          "evidence_id": "ev_1aa655df5afc6352",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_82cbe1b3eb096006": {
          "evidence_id": "ev_82cbe1b3eb096006",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_b7fa196bfa58c18a": {
          "evidence_id": "ev_b7fa196bfa58c18a",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 9300000,
            "upstream_rows": 388,
            "downstream_cents": 8200000,
            "downstream_rows": 328,
            "dropped_count": 60,
            "dropped_cents": 1100000,
            "kept_by_key_cents": {
              "store_id": 1100000,
              "store_code": 0
            },
            "dropped_sample": [
              "o0000805",
              "o0000806",
              "o0000807",
              "o0000808",
              "o0000809",
              "o0000810",
              "o0000811",
              "o0000812",
              "o0000813",
              "o0000814"
            ],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_d6dfde0327cd858e": {
          "evidence_id": "ev_d6dfde0327cd858e",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 9300000,
            "loaded_cents": 9300000,
            "loaded_rows": 388,
            "gap_cents": 0
          }
        },
        "ev_ddb756d4b298c46c": {
          "evidence_id": "ev_ddb756d4b298c46c",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T15:10:00+02:00",
            "changed_lines": [
              "- on o.store_id = s.store_id",
              "+ on o.store_code = s.store_code"
            ],
            "join_only": true,
            "unified_diff": "--- before\n+++ after\n@@ -7,4 +7,4 @@\n     s.region\r\n from {{ ref('stg_orders') }} as o\r\n inner join {{ ref('stg_stores') }} as s\r\n-    on o.store_id = s.store_id\r\n+    on o.store_code = s.store_code\r\n"
          }
        },
        "ev_fb229e77028eba68": {
          "evidence_id": "ev_fb229e77028eba68",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 9300000,
            "before_rows": 388,
            "after_cents": 8200000,
            "after_rows": 328,
            "effect_cents": -1100000
          }
        },
        "ev_fbbd364984146e6b": {
          "evidence_id": "ev_fbbd364984146e6b",
          "kind": "lineage",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.int_orders_with_store",
            "relation_name": "\"snapshot\".\"main\".\"int_orders_with_store\"",
            "materialized": "table",
            "checksum": "422372b85f772798340bbb4eb4fb1a1ae15c40c3d87baaff67b5166c3d23b469",
            "parents": [
              "model.dii.stg_orders",
              "model.dii.stg_stores"
            ],
            "upstream": [
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [
              "model.dii.fct_daily_revenue"
            ],
            "downstream": [
              "model.dii.fct_daily_revenue"
            ],
            "run": {
              "invocation_id": "01a232ef-d169-7662-8377-5f9e286a623f",
              "generated_at": "2026-12-01T18:48:28.838405600Z",
              "status": "success",
              "execution_time_s": 0.0422266,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 728,
            "deployment": {
              "model": "int_orders_with_store",
              "deployed_at": "2026-11-30T15:10:00+02:00",
              "sql_before": "sql/before/int_orders_with_store.sql",
              "sql_after": "sql/after/int_orders_with_store.sql"
            }
          }
        }
      },
      "evaluation": {
        "status": "fully_explained",
        "delta_cents": -1800000,
        "explained_cents": -1800000,
        "unexplained_cents": 0,
        "verdicts": [
          {
            "accepted": true,
            "reason": "independent_source_totals",
            "claim": {
              "claim_type": "source_change",
              "stage": "source",
              "amount_cents": -700000,
              "evidence_ids": [
                "ev_1aa655df5afc6352",
                "ev_d6dfde0327cd858e"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          },
          {
            "accepted": true,
            "reason": "isolated_join_key_change",
            "claim": {
              "claim_type": "pipeline_join_change",
              "stage": "int_orders_with_store",
              "amount_cents": -1100000,
              "evidence_ids": [
                "ev_ddb756d4b298c46c",
                "ev_009c0cbe478f92bf",
                "ev_fb229e77028eba68"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          }
        ]
      },
      "grade": {
        "case_id": "case_004",
        "success": true,
        "diagnosis_correct": true,
        "evidence_sufficient": true,
        "amount_error_cents": 0,
        "unexplained_cents": 0,
        "expected_unexplained_cents": 0,
        "missing_named": [],
        "accepted": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "expected": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "rejected_claims": 0
      }
    },
    {
      "id": "case_004_single_live",
      "label": "case_004 · Single Agent (Live)",
      "tag": "live",
      "category": "Comparison · Single Agent",
      "description": "Same incident investigated by the single agent with all six tools (cheaper & faster than both team modes).",
      "run_dir": "evals/dev_full_20261219/runs/case_004/single_agent/a1",
      "case_id": "case_004",
      "architecture": "single_agent",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 8200000,
        "delta_cents": -1800000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "int_orders_with_store",
          "deployed_at": "2026-11-30T15:10:00+02:00",
          "sql_before": "sql/before/int_orders_with_store.sql",
          "sql_after": "sql/after/int_orders_with_store.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 1,
      "turns": 2,
      "usage": {
        "input_tokens": 6,
        "output_tokens": 729,
        "cache_read_input_tokens": 3477,
        "cache_creation_input_tokens": 1979,
        "total_tokens": 6191,
        "cost_usd": 0.002004,
        "unpriced_calls": 0,
        "calls": 2,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "The independent source control and loaded totals agree in both periods, so there is no load loss. The join inspection also shows no duplicated rows; on the current period the changed store_code join drops rows that the store_id key would retain. The source change and the same-data effect of the deployed join change account for the alert delta; no remainder is unexplained.",
      "trace": [
        {
          "seq": 1,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "compare_metric",
          "input": {
            "periods": [
              "2026-11-23",
              "2026-11-30"
            ]
          },
          "status": "ok",
          "evidence_ids": [
            "ev_b03b212dc75a298e",
            "ev_01745a4b63a19147"
          ]
        },
        {
          "seq": 2,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "check_source_totals",
          "input": {
            "periods": [
              "2026-11-23",
              "2026-11-30"
            ]
          },
          "status": "ok",
          "evidence_ids": [
            "ev_1aa655df5afc6352",
            "ev_d6dfde0327cd858e"
          ]
        },
        {
          "seq": 3,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "inspect_join",
          "input": {
            "model": "int_orders_with_store",
            "periods": [
              "2026-11-23",
              "2026-11-30"
            ]
          },
          "status": "ok",
          "evidence_ids": [
            "ev_82cbe1b3eb096006",
            "ev_b7fa196bfa58c18a"
          ]
        },
        {
          "seq": 4,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "get_model_diff",
          "input": {
            "model": "int_orders_with_store"
          },
          "status": "ok",
          "evidence_ids": [
            "ev_ddb756d4b298c46c"
          ]
        },
        {
          "seq": 5,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "compare_model_versions",
          "input": {
            "model": "int_orders_with_store",
            "periods": [
              "2026-11-23",
              "2026-11-30"
            ]
          },
          "status": "ok",
          "evidence_ids": [
            "ev_009c0cbe478f92bf",
            "ev_fb229e77028eba68"
          ]
        },
        {
          "seq": 6,
          "round": 1,
          "actor": "single_agent",
          "event": "tool_call",
          "tool": "get_lineage_and_runs",
          "input": {
            "model": "fct_daily_revenue"
          },
          "status": "ok",
          "evidence_ids": [
            "ev_56994c962485d41e"
          ]
        },
        {
          "seq": 7,
          "round": 1,
          "actor": "single_agent",
          "event": "submitted",
          "claims": 2
        }
      ],
      "findings": [],
      "evidence": {
        "ev_009c0cbe478f92bf": {
          "evidence_id": "ev_009c0cbe478f92bf",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 10000000,
            "after_rows": 400,
            "effect_cents": 0
          }
        },
        "ev_01745a4b63a19147": {
          "evidence_id": "ev_01745a4b63a19147",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 9300000,
                "rows": 388
              },
              "int_orders_with_store": {
                "cents": 8200000,
                "rows": 328
              },
              "fct_daily_revenue": {
                "cents": 8200000,
                "rows": 1
              }
            }
          }
        },
        "ev_1aa655df5afc6352": {
          "evidence_id": "ev_1aa655df5afc6352",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_56994c962485d41e": {
          "evidence_id": "ev_56994c962485d41e",
          "kind": "lineage",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.fct_daily_revenue",
            "relation_name": "\"snapshot\".\"main\".\"fct_daily_revenue\"",
            "materialized": "table",
            "checksum": "561081ede6ce00263c1b9e844fcd812ffc3565dcf511f5d0c6c77fd015b5cddd",
            "parents": [
              "model.dii.int_orders_with_store"
            ],
            "upstream": [
              "model.dii.int_orders_with_store",
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [],
            "downstream": [],
            "run": {
              "invocation_id": "01a232ef-d169-7662-8377-5f9e286a623f",
              "generated_at": "2026-12-01T18:48:28.838405600Z",
              "status": "success",
              "execution_time_s": 0.0240596,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 2,
            "deployment": null
          }
        },
        "ev_82cbe1b3eb096006": {
          "evidence_id": "ev_82cbe1b3eb096006",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_b03b212dc75a298e": {
          "evidence_id": "ev_b03b212dc75a298e",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10000000,
                "rows": 400
              },
              "fct_daily_revenue": {
                "cents": 10000000,
                "rows": 1
              }
            }
          }
        },
        "ev_b7fa196bfa58c18a": {
          "evidence_id": "ev_b7fa196bfa58c18a",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 9300000,
            "upstream_rows": 388,
            "downstream_cents": 8200000,
            "downstream_rows": 328,
            "dropped_count": 60,
            "dropped_cents": 1100000,
            "kept_by_key_cents": {
              "store_id": 1100000,
              "store_code": 0
            },
            "dropped_sample": [
              "o0000805",
              "o0000806",
              "o0000807",
              "o0000808",
              "o0000809",
              "o0000810",
              "o0000811",
              "o0000812",
              "o0000813",
              "o0000814"
            ],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_d6dfde0327cd858e": {
          "evidence_id": "ev_d6dfde0327cd858e",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 9300000,
            "loaded_cents": 9300000,
            "loaded_rows": 388,
            "gap_cents": 0
          }
        },
        "ev_ddb756d4b298c46c": {
          "evidence_id": "ev_ddb756d4b298c46c",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T15:10:00+02:00",
            "changed_lines": [
              "- on o.store_id = s.store_id",
              "+ on o.store_code = s.store_code"
            ],
            "join_only": true,
            "unified_diff": "--- before\n+++ after\n@@ -7,4 +7,4 @@\n     s.region\r\n from {{ ref('stg_orders') }} as o\r\n inner join {{ ref('stg_stores') }} as s\r\n-    on o.store_id = s.store_id\r\n+    on o.store_code = s.store_code\r\n"
          }
        },
        "ev_fb229e77028eba68": {
          "evidence_id": "ev_fb229e77028eba68",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 9300000,
            "before_rows": 388,
            "after_cents": 8200000,
            "after_rows": 328,
            "effect_cents": -1100000
          }
        }
      },
      "evaluation": {
        "status": "fully_explained",
        "delta_cents": -1800000,
        "explained_cents": -1800000,
        "unexplained_cents": 0,
        "verdicts": [
          {
            "accepted": true,
            "reason": "independent_source_totals",
            "claim": {
              "claim_type": "source_change",
              "stage": "source",
              "amount_cents": -700000,
              "evidence_ids": [
                "ev_1aa655df5afc6352",
                "ev_d6dfde0327cd858e"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          },
          {
            "accepted": true,
            "reason": "isolated_join_key_change",
            "claim": {
              "claim_type": "pipeline_join_change",
              "stage": "int_orders_with_store",
              "amount_cents": -1100000,
              "evidence_ids": [
                "ev_ddb756d4b298c46c",
                "ev_009c0cbe478f92bf",
                "ev_fb229e77028eba68"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          }
        ]
      },
      "grade": {
        "case_id": "case_004",
        "success": true,
        "diagnosis_correct": true,
        "evidence_sufficient": true,
        "amount_error_cents": 0,
        "unexplained_cents": 0,
        "expected_unexplained_cents": 0,
        "missing_named": [],
        "accepted": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "expected": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ],
          [
            "source_change",
            "source",
            -700000
          ]
        ],
        "rejected_claims": 0
      }
    },
    {
      "id": "case_005_team_missing",
      "label": "case_005 · Dynamic Team (Missing Evidence)",
      "tag": "live",
      "category": "Missing Evidence · Abstention",
      "description": "source_control.daily_totals is absent. Pipeline worker proves -EUR 11,000 independently; -EUR 7,000 stays unexplained and the missing table is named.",
      "run_dir": "evals/dev_full_20261219/runs/case_005/team_dynamic/a1",
      "case_id": "case_005",
      "architecture": "team_dynamic",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 8200000,
        "delta_cents": -1800000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "int_orders_with_store",
          "deployed_at": "2026-11-30T15:10:00+02:00",
          "sql_before": "sql/before/int_orders_with_store.sql",
          "sql_after": "sql/after/int_orders_with_store.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 1,
      "turns": {
        "orchestrator": 2,
        "data": 2,
        "pipeline": 3
      },
      "usage": {
        "input_tokens": 21,
        "output_tokens": 2713,
        "cache_read_input_tokens": 9219,
        "cache_creation_input_tokens": 6495,
        "total_tokens": 18448,
        "cost_usd": 0.007,
        "unpriced_calls": 0,
        "calls": 7,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "The join-condition change explains part of the alert: same-data comparisons show no effect on the baseline period and a reduced current-period result after the change. Join inspection found dropped rows in the current period that would be retained using store_id, supporting this join-change explanation; it found no duplicated rows, so join duplication is ruled out. The remaining baseline-to-current movement is not attributed by available evidence. Source change and load loss cannot be distinguished because the independent source_control.daily_totals observation is missing for both periods. No fct_daily_revenue same-data version comparison is available, so no separate fact-model change is established.",
      "trace": [
        {
          "seq": 1,
          "elapsed_s": 1.951,
          "round": 1,
          "actor": "orchestrator",
          "event": "assign",
          "tasks": [
            {
              "task_id": "T1.data",
              "round": 1,
              "worker": "data",
              "question": "For case_005, compare the independent source_control.daily_totals against loaded totals for baseline 2026-11-23 and current 2026-11-30 as of observed_at. Determine source change and load loss separately, and investigate whether the suspicious orders-to-stores join causes row loss or duplication in both periods (including whether dropped rows would match an alternate candidate key). Return evidence IDs and any precise unresolved question.",
              "triggered_by": []
            },
            {
              "task_id": "T1.pipeline",
              "round": 1,
              "worker": "pipeline",
              "question": "For case_005, investigate lineage/runs and SQL for int_orders_with_store and fct_daily_revenue. Compare model versions on the same data for both baseline/current where relevant; determine if a pipeline change or join-condition change explains any metric delta. Return evidence IDs and any precise unresolved question.",
              "triggered_by": []
            }
          ],
          "reason": "Need attribute alert delta among independent source, loading, and transformation/join stages using the report contract; data and pipeline checks can run in parallel.",
          "triggered_by": []
        },
        {
          "seq": 2,
          "elapsed_s": 7.437,
          "round": 1,
          "actor": "data",
          "event": "finding",
          "finding_id": "F1.data",
          "status": "ok",
          "evidence_ids": [
            "ev_0c5385b57435dfbd",
            "ev_b294e4c538c8d49c",
            "ev_750e10f3918f4a8f",
            "ev_1ad5f98eefd6ba49",
            "ev_287924d3302f3582",
            "ev_70248ff92cce268f"
          ],
          "open_question": "Ποια ήταν τα ανεξάρτητα source_control.daily_totals για τις δύο ημερομηνίες; Χωρίς αυτά δεν προσδιορίζονται η πραγματική μεταβολή της πηγής και η απώλεια κατά τη φόρτωση έναντι της πηγής."
        },
        {
          "seq": 3,
          "elapsed_s": 11.931,
          "round": 1,
          "actor": "pipeline",
          "event": "finding",
          "finding_id": "F1.pipeline",
          "status": "ok",
          "evidence_ids": [
            "ev_308e375a976a4f04",
            "ev_1b4a98d6082598f4",
            "ev_dc71178443f0d0d3",
            "ev_82b92e6f729b5180",
            "ev_1b402468c9da5b89",
            "ev_acab6300551ed52b",
            "ev_1ed7ed421781aee3",
            "ev_57a2bb89727e0f44"
          ],
          "open_question": "What caused the -700,000-cent difference already present between the baseline and the current-period pre-change result is not determined by these comparisons. Also, the reported successful invocation was generated after the alert’s observed_at (2026-12-01 05:00Z), so the available run metadata does not establish which run produced the alert-time snapshot."
        },
        {
          "seq": 4,
          "elapsed_s": 15.404,
          "round": 1,
          "actor": "orchestrator",
          "event": "submit",
          "claims": 2
        }
      ],
      "findings": [
        {
          "finding_id": "F1.data",
          "worker": "data",
          "round": 1,
          "question": "For case_005, compare the independent source_control.daily_totals against loaded totals for baseline 2026-11-23 and current 2026-11-30 as of observed_at. Determine source change and load loss separately, and investigate whether the suspicious orders-to-stores join causes row loss or duplication in both periods (including whether dropped rows would match an alternate candidate key). Return evidence IDs and any precise unresolved question.",
          "status": "ok",
          "finding": "Για 2026-11-23, τα loaded totals ήταν 10,000,000 cents σε 400 γραμμές· για 2026-11-30 ήταν 9,300,000 cents σε 388 γραμμές, δηλαδή loaded μεταβολή −700,000 cents. Ωστόσο, τα ανεξάρτητα source_control.daily_totals είναι no_data και για τις δύο ημερομηνίες, άρα δεν μπορεί να μετρηθεί ούτε η μεταβολή της πηγής ούτε το κενό φόρτωσης έναντι της πηγής. Στο join int_orders_with_store, η 2026-11-23 δεν είχε απώλειες ή διπλασιασμούς (400→400 γραμμές, 10,000,000→10,000,000 cents). Στις 2026-11-30 χάθηκαν 60 γραμμές αξίας 1,100,000 cents (388→328, 9,300,000→8,200,000 cents), χωρίς διπλασιασμούς. Οι χαμένες γραμμές θα διατηρούνταν με το candidate key store_id (1,100,000 cents), αλλά όχι με store_code (0 cents).",
          "open_question": "Ποια ήταν τα ανεξάρτητα source_control.daily_totals για τις δύο ημερομηνίες; Χωρίς αυτά δεν προσδιορίζονται η πραγματική μεταβολή της πηγής και η απώλεια κατά τη φόρτωση έναντι της πηγής.",
          "evidence_ids": [
            "ev_0c5385b57435dfbd",
            "ev_b294e4c538c8d49c",
            "ev_750e10f3918f4a8f",
            "ev_1ad5f98eefd6ba49",
            "ev_287924d3302f3582",
            "ev_70248ff92cce268f"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "compare_metric",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_0c5385b57435dfbd",
                "ev_b294e4c538c8d49c"
              ]
            },
            {
              "tool": "check_source_totals",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_750e10f3918f4a8f",
                "ev_1ad5f98eefd6ba49"
              ]
            },
            {
              "tool": "inspect_join",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_287924d3302f3582",
                "ev_70248ff92cce268f"
              ]
            }
          ],
          "turns": 2
        },
        {
          "finding_id": "F1.pipeline",
          "worker": "pipeline",
          "round": 1,
          "question": "For case_005, investigate lineage/runs and SQL for int_orders_with_store and fct_daily_revenue. Compare model versions on the same data for both baseline/current where relevant; determine if a pipeline change or join-condition change explains any metric delta. Return evidence IDs and any precise unresolved question.",
          "status": "ok",
          "finding": "`int_orders_with_store` is upstream of `fct_daily_revenue`; its deployment on 2026-11-30 15:10 +02 changed only the join condition from `o.store_id = s.store_id` to `o.store_code = s.store_code` (ev_308e375a976a4f04, ev_1b4a98d6082598f4). Same-data version comparison shows no effect on 2026-11-23 (before/after 10,000,000 cents, 400 rows), but on 2026-11-30 the join change reduces the result from 9,300,000 cents / 388 rows to 8,200,000 cents / 328 rows: -1,100,000 cents and 60 rows (ev_1b402468c9da5b89, ev_acab6300551ed52b). This matches the alert’s observed current value of 8,200,000 cents. Of the alert’s -1,800,000-cent baseline-to-current change, -1,100,000 cents is attributable to the changed join in this same-data comparison; the remaining -700,000 cents is already present in the pre-change current result versus baseline (9,300,000 vs 10,000,000 cents). `fct_daily_revenue` has no deployment/SQL-version comparison in this case, so its version comparison returned no_data (ev_82b92e6f729b5180, ev_1ed7ed421781aee3, ev_57a2bb89727e0f44). Both models’ lineage reports show a successful shared dbt invocation `01a232ef-e955-71b1-b77b-b44945a0c8a8` generated 2026-12-01 18:48:33.977Z; snapshot row counts are 728 for the intermediate and 2 for the fact (ev_308e375a976a4f04, ev_dc71178443f0d0d3).",
          "open_question": "What caused the -700,000-cent difference already present between the baseline and the current-period pre-change result is not determined by these comparisons. Also, the reported successful invocation was generated after the alert’s observed_at (2026-12-01 05:00Z), so the available run metadata does not establish which run produced the alert-time snapshot.",
          "evidence_ids": [
            "ev_308e375a976a4f04",
            "ev_1b4a98d6082598f4",
            "ev_dc71178443f0d0d3",
            "ev_82b92e6f729b5180",
            "ev_1b402468c9da5b89",
            "ev_acab6300551ed52b",
            "ev_1ed7ed421781aee3",
            "ev_57a2bb89727e0f44"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_308e375a976a4f04"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_1b4a98d6082598f4"
              ]
            },
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_dc71178443f0d0d3"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_82b92e6f729b5180"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_1b402468c9da5b89",
                "ev_acab6300551ed52b"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "fct_daily_revenue",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_1ed7ed421781aee3",
                "ev_57a2bb89727e0f44"
              ]
            }
          ],
          "turns": 3
        }
      ],
      "evidence": {
        "ev_0c5385b57435dfbd": {
          "evidence_id": "ev_0c5385b57435dfbd",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10000000,
                "rows": 400
              },
              "fct_daily_revenue": {
                "cents": 10000000,
                "rows": 1
              }
            }
          }
        },
        "ev_1ad5f98eefd6ba49": {
          "evidence_id": "ev_1ad5f98eefd6ba49",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "no_data",
          "missing": [
            "source_control.daily_totals"
          ],
          "error": null,
          "result": {
            "control_cents": null,
            "loaded_cents": 9300000,
            "loaded_rows": 388,
            "gap_cents": null
          }
        },
        "ev_1b402468c9da5b89": {
          "evidence_id": "ev_1b402468c9da5b89",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 10000000,
            "after_rows": 400,
            "effect_cents": 0
          }
        },
        "ev_1b4a98d6082598f4": {
          "evidence_id": "ev_1b4a98d6082598f4",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T15:10:00+02:00",
            "changed_lines": [
              "- on o.store_id = s.store_id",
              "+ on o.store_code = s.store_code"
            ],
            "join_only": true,
            "unified_diff": "--- before\n+++ after\n@@ -7,4 +7,4 @@\n     s.region\r\n from {{ ref('stg_orders') }} as o\r\n inner join {{ ref('stg_stores') }} as s\r\n-    on o.store_id = s.store_id\r\n+    on o.store_code = s.store_code\r\n"
          }
        },
        "ev_1ed7ed421781aee3": {
          "evidence_id": "ev_1ed7ed421781aee3",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-23",
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case (no before/after SQL)"
          ],
          "error": null,
          "result": {}
        },
        "ev_287924d3302f3582": {
          "evidence_id": "ev_287924d3302f3582",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_308e375a976a4f04": {
          "evidence_id": "ev_308e375a976a4f04",
          "kind": "lineage",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.int_orders_with_store",
            "relation_name": "\"snapshot\".\"main\".\"int_orders_with_store\"",
            "materialized": "table",
            "checksum": "422372b85f772798340bbb4eb4fb1a1ae15c40c3d87baaff67b5166c3d23b469",
            "parents": [
              "model.dii.stg_orders",
              "model.dii.stg_stores"
            ],
            "upstream": [
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [
              "model.dii.fct_daily_revenue"
            ],
            "downstream": [
              "model.dii.fct_daily_revenue"
            ],
            "run": {
              "invocation_id": "01a232ef-e955-71b1-b77b-b44945a0c8a8",
              "generated_at": "2026-12-01T18:48:33.977407800Z",
              "status": "success",
              "execution_time_s": 0.0472227,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 728,
            "deployment": {
              "model": "int_orders_with_store",
              "deployed_at": "2026-11-30T15:10:00+02:00",
              "sql_before": "sql/before/int_orders_with_store.sql",
              "sql_after": "sql/after/int_orders_with_store.sql"
            }
          }
        },
        "ev_57a2bb89727e0f44": {
          "evidence_id": "ev_57a2bb89727e0f44",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-30",
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case (no before/after SQL)"
          ],
          "error": null,
          "result": {}
        },
        "ev_70248ff92cce268f": {
          "evidence_id": "ev_70248ff92cce268f",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 9300000,
            "upstream_rows": 388,
            "downstream_cents": 8200000,
            "downstream_rows": 328,
            "dropped_count": 60,
            "dropped_cents": 1100000,
            "kept_by_key_cents": {
              "store_id": 1100000,
              "store_code": 0
            },
            "dropped_sample": [
              "o0000805",
              "o0000806",
              "o0000807",
              "o0000808",
              "o0000809",
              "o0000810",
              "o0000811",
              "o0000812",
              "o0000813",
              "o0000814"
            ],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_750e10f3918f4a8f": {
          "evidence_id": "ev_750e10f3918f4a8f",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "no_data",
          "missing": [
            "source_control.daily_totals"
          ],
          "error": null,
          "result": {
            "control_cents": null,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": null
          }
        },
        "ev_82b92e6f729b5180": {
          "evidence_id": "ev_82b92e6f729b5180",
          "kind": "model_diff",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "no_data",
          "missing": [
            "a deployment of fct_daily_revenue in this case"
          ],
          "error": null,
          "result": {}
        },
        "ev_acab6300551ed52b": {
          "evidence_id": "ev_acab6300551ed52b",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 9300000,
            "before_rows": 388,
            "after_cents": 8200000,
            "after_rows": 328,
            "effect_cents": -1100000
          }
        },
        "ev_b294e4c538c8d49c": {
          "evidence_id": "ev_b294e4c538c8d49c",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 9300000,
                "rows": 388
              },
              "int_orders_with_store": {
                "cents": 8200000,
                "rows": 328
              },
              "fct_daily_revenue": {
                "cents": 8200000,
                "rows": 1
              }
            }
          }
        },
        "ev_dc71178443f0d0d3": {
          "evidence_id": "ev_dc71178443f0d0d3",
          "kind": "lineage",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.fct_daily_revenue",
            "relation_name": "\"snapshot\".\"main\".\"fct_daily_revenue\"",
            "materialized": "table",
            "checksum": "561081ede6ce00263c1b9e844fcd812ffc3565dcf511f5d0c6c77fd015b5cddd",
            "parents": [
              "model.dii.int_orders_with_store"
            ],
            "upstream": [
              "model.dii.int_orders_with_store",
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [],
            "downstream": [],
            "run": {
              "invocation_id": "01a232ef-e955-71b1-b77b-b44945a0c8a8",
              "generated_at": "2026-12-01T18:48:33.977407800Z",
              "status": "success",
              "execution_time_s": 0.0245266,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 2,
            "deployment": null
          }
        }
      },
      "evaluation": {
        "status": "partially_explained",
        "delta_cents": -1800000,
        "explained_cents": -1100000,
        "unexplained_cents": -700000,
        "verdicts": [
          {
            "accepted": true,
            "reason": "isolated_join_key_change",
            "claim": {
              "claim_type": "pipeline_join_change",
              "stage": "int_orders_with_store",
              "amount_cents": -1100000,
              "evidence_ids": [
                "ev_1b4a98d6082598f4",
                "ev_1b402468c9da5b89",
                "ev_acab6300551ed52b"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          },
          {
            "accepted": true,
            "reason": "named_missing_observation",
            "claim": {
              "claim_type": "insufficient_evidence",
              "stage": "loaded",
              "amount_cents": -700000,
              "evidence_ids": [
                "ev_750e10f3918f4a8f",
                "ev_1ad5f98eefd6ba49"
              ],
              "missing_observation": "source_control.daily_totals",
              "compatible_explanations": [
                "source_change",
                "load_loss"
              ]
            }
          }
        ]
      },
      "grade": {
        "case_id": "case_005",
        "success": true,
        "diagnosis_correct": true,
        "evidence_sufficient": true,
        "amount_error_cents": 0,
        "unexplained_cents": -700000,
        "expected_unexplained_cents": -700000,
        "missing_named": [
          "source_control.daily_totals"
        ],
        "accepted": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ]
        ],
        "expected": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1100000
          ]
        ],
        "rejected_claims": 0
      }
    },
    {
      "id": "case_001_team_typo_fail",
      "label": "case_001 · Dynamic Team (Failure: ID Typo)",
      "tag": "live",
      "category": "Genuine Failure · Evidence ID Hallucination",
      "description": "Orchestrator got diagnosis right (diagnosis_correct=true), but copied a 17-char evidence_id typo (ev_42102bc1c2c2dee76). The code evaluator rejected the claim.",
      "run_dir": "evals/dev_full_20261219/runs/case_001/team_dynamic/a2",
      "case_id": "case_001",
      "architecture": "team_dynamic",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 8200000,
        "delta_cents": -1800000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "int_orders_with_store",
          "deployed_at": "2026-11-30T15:10:00+02:00",
          "sql_before": "sql/before/int_orders_with_store.sql",
          "sql_after": "sql/after/int_orders_with_store.sql"
        },
        {
          "model": "fct_daily_revenue",
          "deployed_at": "2026-11-30T16:45:00+02:00",
          "sql_before": "sql/before/fct_daily_revenue.sql",
          "sql_after": "sql/after/fct_daily_revenue.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 1,
      "turns": {
        "orchestrator": 2,
        "data": 2,
        "pipeline": 2
      },
      "usage": {
        "input_tokens": 18,
        "output_tokens": 1765,
        "cache_read_input_tokens": 7229,
        "cache_creation_input_tokens": 6162,
        "total_tokens": 15174,
        "cost_usd": 0.004871,
        "unpriced_calls": 0,
        "calls": 6,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "The join-key change in int_orders_with_store explains the alert: the same-data comparison has no effect on baseline and reproduces the current-period decline. The join inspection also shows the dropped current-period rows are recoverable by store_id, not store_code. Source and loaded totals agree in both periods, so no source change or load loss is supported. The fct_daily_revenue change has zero same-data revenue effect. No unexplained change remains based on the observed alert delta.",
      "trace": [
        {
          "seq": 1,
          "elapsed_s": 2.039,
          "round": 1,
          "actor": "orchestrator",
          "event": "assign",
          "tasks": [
            {
              "task_id": "T1.data",
              "round": 1,
              "worker": "data",
              "question": "For case_001 and both periods (2026-11-23 baseline, 2026-11-30 current), check independent source_control daily totals versus loaded totals, and inspect the suspicious orders-to-stores join for dropped rows/duplicated cents. Return exact evidence IDs and whether join row loss is recoverable by another candidate key.",
              "triggered_by": []
            },
            {
              "task_id": "T1.pipeline",
              "round": 1,
              "worker": "pipeline",
              "question": "For case_001, investigate lineage/runs and SQL changes for int_orders_with_store and fct_daily_revenue. Compare model versions on the same data for both periods to determine whether a pipeline transformation change explains the alert; identify exact evidence IDs.",
              "triggered_by": []
            }
          ],
          "reason": "Establish independent source/load contribution and join behavior alongside same-data pipeline comparisons; both are needed to attribute the alert across stages.",
          "triggered_by": []
        },
        {
          "seq": 2,
          "elapsed_s": 6.81,
          "round": 1,
          "actor": "data",
          "event": "finding",
          "finding_id": "F1.data",
          "status": "ok",
          "evidence_ids": [
            "ev_5ca2eaebee59e9d7",
            "ev_d8644f2fc25d7e3b",
            "ev_6cf793161268b8e5",
            "ev_3cbe923847cacb4c",
            "ev_387c8e2c7c0368bf",
            "ev_b0b50d34d1a05dd4"
          ],
          "open_question": "The provided evidence identifies the candidate key recovery amount but does not establish why store_code fails to match those orders or whether the candidate-key change has been validated for other periods."
        },
        {
          "seq": 3,
          "elapsed_s": 8.307,
          "round": 1,
          "actor": "pipeline",
          "event": "finding",
          "finding_id": "F1.pipeline",
          "status": "ok",
          "evidence_ids": [
            "ev_1665668bc89d7b5e",
            "ev_373fdc6852c58a4c",
            "ev_0f90bcb627c7a1d4",
            "ev_42102bc1c2cdee76",
            "ev_55bf5939bbb05c81",
            "ev_bfbf118dbfb3ea3c",
            "ev_306892e1cc13a3c8",
            "ev_8719da5dfed9aa65"
          ],
          "open_question": "The evidence does not identify which individual orders or stores account for the 72-row reduction, or why the store_code join drops them."
        },
        {
          "seq": 4,
          "elapsed_s": 11.156,
          "round": 1,
          "actor": "orchestrator",
          "event": "submit",
          "claims": 1
        }
      ],
      "findings": [
        {
          "finding_id": "F1.data",
          "worker": "data",
          "round": 1,
          "question": "For case_001 and both periods (2026-11-23 baseline, 2026-11-30 current), check independent source_control daily totals versus loaded totals, and inspect the suspicious orders-to-stores join for dropped rows/duplicated cents. Return exact evidence IDs and whether join row loss is recoverable by another candidate key.",
          "status": "ok",
          "finding": "For 2026-11-23, independent source control and loaded totals both equal 10,000,000 cents (gap 0; 400 loaded rows). The join has 400 upstream/downstream rows and no dropped or duplicated cents. For 2026-11-30, source control and loaded totals also both equal 10,000,000 cents (gap 0; 400 loaded rows), so the loss is not present at source-to-load. At the suspicious join, 72 rows worth 1,800,000 cents are dropped: downstream is 8,200,000 cents across 328 rows, with no duplicated rows or cents. The candidate store_id key would recover the dropped 1,800,000 cents; store_code would recover 0. This matches the 1,800,000-cent decline first appearing at int_orders_with_store, while loaded stays flat.",
          "open_question": "The provided evidence identifies the candidate key recovery amount but does not establish why store_code fails to match those orders or whether the candidate-key change has been validated for other periods.",
          "evidence_ids": [
            "ev_5ca2eaebee59e9d7",
            "ev_d8644f2fc25d7e3b",
            "ev_6cf793161268b8e5",
            "ev_3cbe923847cacb4c",
            "ev_387c8e2c7c0368bf",
            "ev_b0b50d34d1a05dd4"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "compare_metric",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_387c8e2c7c0368bf",
                "ev_b0b50d34d1a05dd4"
              ]
            },
            {
              "tool": "check_source_totals",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_5ca2eaebee59e9d7",
                "ev_d8644f2fc25d7e3b"
              ]
            },
            {
              "tool": "inspect_join",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_6cf793161268b8e5",
                "ev_3cbe923847cacb4c"
              ]
            }
          ],
          "turns": 2
        },
        {
          "finding_id": "F1.pipeline",
          "worker": "pipeline",
          "round": 1,
          "question": "For case_001, investigate lineage/runs and SQL changes for int_orders_with_store and fct_daily_revenue. Compare model versions on the same data for both periods to determine whether a pipeline transformation change explains the alert; identify exact evidence IDs.",
          "status": "ok",
          "finding": "For case_001, lineage confirms `int_orders_with_store` feeds `fct_daily_revenue`, and the successful dbt run for both models was invocation `01a232fc-ed35-7530-83de-06b116b7f559` (generated 2026-12-01T19:02:47.655Z). `int_orders_with_store` changed its join key from `o.store_id = s.store_id` to `o.store_code = s.store_code`, deployed 2026-11-30 15:10 +02:00. On identical data, this version change had no effect on 2026-11-23 (10,000,000 cents; 400 rows before and after), but reduced 2026-11-30 from 10,000,000 cents/400 rows to 8,200,000 cents/328 rows: an effect of -1,800,000 cents and -72 rows, matching the alert delta. `fct_daily_revenue` changed only by adding `count(*) as order_count`, deployed 2026-11-30 16:45 +02:00. Comparing versions on identical data showed zero revenue effect on both periods (2026-11-23: 10,000,000 cents; 2026-11-30: 8,200,000 cents). The evidence therefore shows the int model transformation change explains the alert in the same-data comparison; the fct change does not.",
          "open_question": "The evidence does not identify which individual orders or stores account for the 72-row reduction, or why the store_code join drops them.",
          "evidence_ids": [
            "ev_1665668bc89d7b5e",
            "ev_373fdc6852c58a4c",
            "ev_0f90bcb627c7a1d4",
            "ev_42102bc1c2cdee76",
            "ev_55bf5939bbb05c81",
            "ev_bfbf118dbfb3ea3c",
            "ev_306892e1cc13a3c8",
            "ev_8719da5dfed9aa65"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_1665668bc89d7b5e"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_373fdc6852c58a4c"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_0f90bcb627c7a1d4",
                "ev_42102bc1c2cdee76"
              ]
            },
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_55bf5939bbb05c81"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_bfbf118dbfb3ea3c"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "fct_daily_revenue",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_306892e1cc13a3c8",
                "ev_8719da5dfed9aa65"
              ]
            }
          ],
          "turns": 2
        }
      ],
      "evidence": {
        "ev_0f90bcb627c7a1d4": {
          "evidence_id": "ev_0f90bcb627c7a1d4",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 10000000,
            "after_rows": 400,
            "effect_cents": 0
          }
        },
        "ev_1665668bc89d7b5e": {
          "evidence_id": "ev_1665668bc89d7b5e",
          "kind": "lineage",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.int_orders_with_store",
            "relation_name": "\"snapshot\".\"main\".\"int_orders_with_store\"",
            "materialized": "table",
            "checksum": "422372b85f772798340bbb4eb4fb1a1ae15c40c3d87baaff67b5166c3d23b469",
            "parents": [
              "model.dii.stg_orders",
              "model.dii.stg_stores"
            ],
            "upstream": [
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [
              "model.dii.fct_daily_revenue"
            ],
            "downstream": [
              "model.dii.fct_daily_revenue"
            ],
            "run": {
              "invocation_id": "01a232fc-ed35-7530-83de-06b116b7f559",
              "generated_at": "2026-12-01T19:02:47.655005200Z",
              "status": "success",
              "execution_time_s": 0.0272853,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 728,
            "deployment": {
              "model": "int_orders_with_store",
              "deployed_at": "2026-11-30T15:10:00+02:00",
              "sql_before": "sql/before/int_orders_with_store.sql",
              "sql_after": "sql/after/int_orders_with_store.sql"
            }
          }
        },
        "ev_306892e1cc13a3c8": {
          "evidence_id": "ev_306892e1cc13a3c8",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 1,
            "after_cents": 10000000,
            "after_rows": 1,
            "effect_cents": 0
          }
        },
        "ev_373fdc6852c58a4c": {
          "evidence_id": "ev_373fdc6852c58a4c",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T15:10:00+02:00",
            "changed_lines": [
              "- on o.store_id = s.store_id",
              "+ on o.store_code = s.store_code"
            ],
            "join_only": true,
            "unified_diff": "--- before\n+++ after\n@@ -7,4 +7,4 @@\n     s.region\r\n from {{ ref('stg_orders') }} as o\r\n inner join {{ ref('stg_stores') }} as s\r\n-    on o.store_id = s.store_id\r\n+    on o.store_code = s.store_code\r\n"
          }
        },
        "ev_387c8e2c7c0368bf": {
          "evidence_id": "ev_387c8e2c7c0368bf",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10000000,
                "rows": 400
              },
              "fct_daily_revenue": {
                "cents": 10000000,
                "rows": 1
              }
            }
          }
        },
        "ev_3cbe923847cacb4c": {
          "evidence_id": "ev_3cbe923847cacb4c",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 8200000,
            "downstream_rows": 328,
            "dropped_count": 72,
            "dropped_cents": 1800000,
            "kept_by_key_cents": {
              "store_id": 1800000,
              "store_code": 0
            },
            "dropped_sample": [
              "o0000805",
              "o0000806",
              "o0000807",
              "o0000808",
              "o0000809",
              "o0000810",
              "o0000811",
              "o0000812",
              "o0000813",
              "o0000814"
            ],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_42102bc1c2cdee76": {
          "evidence_id": "ev_42102bc1c2cdee76",
          "kind": "version_comparison",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 400,
            "after_cents": 8200000,
            "after_rows": 328,
            "effect_cents": -1800000
          }
        },
        "ev_55bf5939bbb05c81": {
          "evidence_id": "ev_55bf5939bbb05c81",
          "kind": "lineage",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.fct_daily_revenue",
            "relation_name": "\"snapshot\".\"main\".\"fct_daily_revenue\"",
            "materialized": "table",
            "checksum": "f076cf175951b72eac17c125f6c45f4e3c6b19455ca7aa56dabcd94a78137b07",
            "parents": [
              "model.dii.int_orders_with_store"
            ],
            "upstream": [
              "model.dii.int_orders_with_store",
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [],
            "downstream": [],
            "run": {
              "invocation_id": "01a232fc-ed35-7530-83de-06b116b7f559",
              "generated_at": "2026-12-01T19:02:47.655005200Z",
              "status": "success",
              "execution_time_s": 0.0176661,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 2,
            "deployment": {
              "model": "fct_daily_revenue",
              "deployed_at": "2026-11-30T16:45:00+02:00",
              "sql_before": "sql/before/fct_daily_revenue.sql",
              "sql_after": "sql/after/fct_daily_revenue.sql"
            }
          }
        },
        "ev_5ca2eaebee59e9d7": {
          "evidence_id": "ev_5ca2eaebee59e9d7",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_6cf793161268b8e5": {
          "evidence_id": "ev_6cf793161268b8e5",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_8719da5dfed9aa65": {
          "evidence_id": "ev_8719da5dfed9aa65",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 8200000,
            "before_rows": 1,
            "after_cents": 8200000,
            "after_rows": 1,
            "effect_cents": 0
          }
        },
        "ev_b0b50d34d1a05dd4": {
          "evidence_id": "ev_b0b50d34d1a05dd4",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 8200000,
                "rows": 328
              },
              "fct_daily_revenue": {
                "cents": 8200000,
                "rows": 1
              }
            }
          }
        },
        "ev_bfbf118dbfb3ea3c": {
          "evidence_id": "ev_bfbf118dbfb3ea3c",
          "kind": "model_diff",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T16:45:00+02:00",
            "changed_lines": [
              "+ count(*) as order_count"
            ],
            "join_only": false,
            "unified_diff": "--- before\n+++ after\n@@ -1,5 +1,6 @@\n select\r\n     business_date,\r\n-    sum(net_cents) as net_revenue_cents\r\n+    sum(net_cents) as net_revenue_cents,\r\n+    count(*) as order_count\r\n from {{ ref('int_orders_with_store') }}\r\n group by business_date\r\n"
          }
        },
        "ev_d8644f2fc25d7e3b": {
          "evidence_id": "ev_d8644f2fc25d7e3b",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        }
      },
      "evaluation": {
        "status": "unexplained",
        "delta_cents": -1800000,
        "explained_cents": 0,
        "unexplained_cents": -1800000,
        "verdicts": [
          {
            "accepted": false,
            "reason": "evidence ev_42102bc1c2c2dee76 does not exist",
            "claim": {
              "claim_type": "pipeline_join_change",
              "stage": "int_orders_with_store",
              "amount_cents": null,
              "evidence_ids": [
                "ev_373fdc6852c58a4c",
                "ev_0f90bcb627c7a1d4",
                "ev_42102bc1c2c2dee76"
              ],
              "missing_observation": "",
              "compatible_explanations": []
            }
          }
        ]
      },
      "grade": {
        "case_id": "case_001",
        "success": false,
        "diagnosis_correct": true,
        "evidence_sufficient": false,
        "amount_error_cents": 1800000,
        "unexplained_cents": -1800000,
        "expected_unexplained_cents": 0,
        "missing_named": [],
        "accepted": [],
        "expected": [
          [
            "pipeline_join_change",
            "int_orders_with_store",
            -1800000
          ]
        ],
        "rejected_claims": 1
      }
    },
    {
      "id": "case_007_fixed_empty_fail",
      "label": "case_007 · Fixed Team (Failure: Missed Cause)",
      "tag": "live",
      "category": "Genuine Failure · Synthesis Omission",
      "description": "Fixed team submitted 0 claims and missed the +EUR 5,000 join duplication (diagnosis_correct=false, success=false).",
      "run_dir": "evals/dev_full_20261219/runs/case_007/team_fixed/a1",
      "case_id": "case_007",
      "architecture": "team_fixed",
      "model": "gpt-6-luna",
      "provider": "openai",
      "alert": {
        "metric": "daily_net_revenue",
        "stage": "fct_daily_revenue",
        "baseline_period": "2026-11-23",
        "current_period": "2026-11-30",
        "baseline_cents": 10000000,
        "observed_cents": 10500000,
        "delta_cents": 500000
      },
      "observed_at": "2026-12-01T05:00:00+00:00",
      "deployments": [
        {
          "model": "fct_daily_revenue",
          "deployed_at": "2026-11-30T16:45:00+02:00",
          "sql_before": "sql/before/fct_daily_revenue.sql",
          "sql_after": "sql/after/fct_daily_revenue.sql"
        }
      ],
      "stop": "submitted",
      "rounds": 1,
      "turns": {
        "orchestrator": 1,
        "data": 2,
        "pipeline": 4
      },
      "usage": {
        "input_tokens": 21,
        "output_tokens": 2294,
        "cache_read_input_tokens": 8933,
        "cache_creation_input_tokens": 5581,
        "total_tokens": 16829,
        "cost_usd": 0.006041,
        "unpriced_calls": 0,
        "calls": 7,
        "models": [
          "gpt-6-luna"
        ],
        "prices_per_mtok": {
          "input": 0.1,
          "output": 2.0,
          "cached": 0.1,
          "cache_write": 0.1
        }
      },
      "notes": "The source and loaded totals agree in both periods, so the findings rule out a source change and load loss (ev_aeee204ba0590743, ev_a0e6ff65cfabc94c). The recorded fct_daily_revenue SQL change has zero same-data revenue effect in both periods (ev_4a565a954ac32ede, ev_b7517f309920a5bf). The stage totals locate the increase first at int_orders_with_store in the current period (ev_647edc9c8fb7e50b, ev_6af06927c3d6671a), but the cited join-inspection summaries do not show duplicated_cents for both periods, as required to claim join_duplication. Therefore the evidence supplied for this report does not support attributing a quantified part of the alert to the join; that part remains unexplained. The finding narrative mentions current-period duplicate rows and value, but its listed evidence summaries do not substantiate the required duplication observation.",
      "trace": [
        {
          "seq": 1,
          "elapsed_s": 0.009,
          "round": 1,
          "actor": "orchestrator",
          "event": "assign",
          "tasks": [
            {
              "task_id": "T1.data",
              "round": 1,
              "worker": "data",
              "question": "Where in the pipeline, and in which period, does the change appear? Do the loaded orders agree with the independent source total in both periods? Did any JOIN drop or duplicate rows?",
              "triggered_by": []
            },
            {
              "task_id": "T1.pipeline",
              "round": 1,
              "worker": "pipeline",
              "question": "Which models changed since the baseline period, what changed in their SQL, and what difference does each change make on the same data in both periods?",
              "triggered_by": []
            }
          ],
          "reason": "fixed assignment"
        },
        {
          "seq": 2,
          "elapsed_s": 4.983,
          "round": 1,
          "actor": "data",
          "event": "finding",
          "finding_id": "F1.data",
          "status": "ok",
          "evidence_ids": [
            "ev_647edc9c8fb7e50b",
            "ev_6af06927c3d6671a",
            "ev_aeee204ba0590743",
            "ev_a0e6ff65cfabc94c",
            "ev_85875efdd3b0c0cf",
            "ev_a975e1a097e5119d"
          ],
          "open_question": "Δεν προσδιορίζεται από αυτά τα αποτελέσματα ποια ακριβώς εγγραφή/συνθήκη του JOIN προκάλεσε τις 20 διπλοεγγραφές· το αποτέλεσμα της επιθεώρησης δίνει πλήθος και αξία, όχι αναλυτικές διπλές εγγραφές."
        },
        {
          "seq": 3,
          "elapsed_s": 11.254,
          "round": 1,
          "actor": "pipeline",
          "event": "finding",
          "finding_id": "F1.pipeline",
          "status": "ok",
          "evidence_ids": [
            "ev_49903753a82a5666",
            "ev_a3b9e75964a4618c",
            "ev_4a565a954ac32ede",
            "ev_b7517f309920a5bf",
            "ev_30e5ff6512973127",
            "ev_c6c317866adff457",
            "ev_3a6eb7ab8d67c91a"
          ],
          "open_question": "The available case records show no deployments for the upstream models, but do not establish whether any upstream SQL changed outside the recorded deployments."
        },
        {
          "seq": 4,
          "elapsed_s": 14.98,
          "round": 1,
          "actor": "orchestrator",
          "event": "submit",
          "claims": 0
        }
      ],
      "findings": [
        {
          "finding_id": "F1.data",
          "worker": "data",
          "round": 1,
          "question": "Where in the pipeline, and in which period, does the change appear? Do the loaded orders agree with the independent source total in both periods? Did any JOIN drop or duplicate rows?",
          "status": "ok",
          "finding": "Η μεταβολή εμφανίζεται πρώτα στο int_orders_with_store για την τρέχουσα περίοδο 2026-11-30: το loaded μένει στα 10.000.000 cents και στις δύο περιόδους (διαφορά 0), ενώ το int_orders_with_store και το fct_daily_revenue αυξάνονται από 10.000.000 σε 10.500.000 cents (+500.000). Στις 2026-11-23 όλα τα στάδια είναι 10.000.000 cents. Τα loaded orders συμφωνούν με το ανεξάρτητο source control και στις δύο περιόδους: control και loaded είναι 10.000.000 cents, gap 0, με 400 loaded rows ανά περίοδο. Ο έλεγχος JOIN δεν βρίσκει dropped rows. Για 2026-11-30 βρίσκει 20 duplicated rows αξίας 500.000 cents (400 upstream rows/10.000.000 cents έναντι 420 downstream rows/10.500.000 cents). Για 2026-11-23 δεν βρίσκει ούτε dropped ούτε duplicated rows.",
          "open_question": "Δεν προσδιορίζεται από αυτά τα αποτελέσματα ποια ακριβώς εγγραφή/συνθήκη του JOIN προκάλεσε τις 20 διπλοεγγραφές· το αποτέλεσμα της επιθεώρησης δίνει πλήθος και αξία, όχι αναλυτικές διπλές εγγραφές.",
          "evidence_ids": [
            "ev_647edc9c8fb7e50b",
            "ev_6af06927c3d6671a",
            "ev_aeee204ba0590743",
            "ev_a0e6ff65cfabc94c",
            "ev_85875efdd3b0c0cf",
            "ev_a975e1a097e5119d"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "compare_metric",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_647edc9c8fb7e50b",
                "ev_6af06927c3d6671a"
              ]
            },
            {
              "tool": "check_source_totals",
              "input": {
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_aeee204ba0590743",
                "ev_a0e6ff65cfabc94c"
              ]
            },
            {
              "tool": "inspect_join",
              "input": {
                "model": "int_orders_with_store",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_85875efdd3b0c0cf",
                "ev_a975e1a097e5119d"
              ]
            }
          ],
          "turns": 2
        },
        {
          "finding_id": "F1.pipeline",
          "worker": "pipeline",
          "round": 1,
          "question": "Which models changed since the baseline period, what changed in their SQL, and what difference does each change make on the same data in both periods?",
          "status": "ok",
          "finding": "The only model with a recorded deployment since baseline is `fct_daily_revenue`, deployed 2026-11-30 16:45 +02:00. Its SQL change adds `count(*) as order_count`; the `sum(net_cents) as net_revenue_cents` calculation is unchanged. On identical data, this change had 0-cent revenue effect in both periods: 2026-11-23 remained 10,000,000 cents (1 row before and after), and 2026-11-30 remained 10,500,000 cents (1 row before and after). No deployment in this case was recorded for `int_orders_with_store`, `stg_orders`, or `stg_stores`.",
          "open_question": "The available case records show no deployments for the upstream models, but do not establish whether any upstream SQL changed outside the recorded deployments.",
          "evidence_ids": [
            "ev_49903753a82a5666",
            "ev_a3b9e75964a4618c",
            "ev_4a565a954ac32ede",
            "ev_b7517f309920a5bf",
            "ev_30e5ff6512973127",
            "ev_c6c317866adff457",
            "ev_3a6eb7ab8d67c91a"
          ],
          "unknown_evidence_ids": [],
          "tool_calls": [
            {
              "tool": "get_lineage_and_runs",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_49903753a82a5666"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "fct_daily_revenue"
              },
              "status": "ok",
              "evidence_ids": [
                "ev_a3b9e75964a4618c"
              ]
            },
            {
              "tool": "compare_model_versions",
              "input": {
                "model": "fct_daily_revenue",
                "periods": [
                  "2026-11-23",
                  "2026-11-30"
                ]
              },
              "status": "ok",
              "evidence_ids": [
                "ev_4a565a954ac32ede",
                "ev_b7517f309920a5bf"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "int_orders_with_store"
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_30e5ff6512973127"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "stg_orders"
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_c6c317866adff457"
              ]
            },
            {
              "tool": "get_model_diff",
              "input": {
                "model": "stg_stores"
              },
              "status": "no_data",
              "evidence_ids": [
                "ev_3a6eb7ab8d67c91a"
              ]
            }
          ],
          "turns": 4
        }
      ],
      "evidence": {
        "ev_30e5ff6512973127": {
          "evidence_id": "ev_30e5ff6512973127",
          "kind": "model_diff",
          "stage": "int_orders_with_store",
          "period": null,
          "status": "no_data",
          "missing": [
            "a deployment of int_orders_with_store in this case"
          ],
          "error": null,
          "result": {}
        },
        "ev_3a6eb7ab8d67c91a": {
          "evidence_id": "ev_3a6eb7ab8d67c91a",
          "kind": "model_diff",
          "stage": "stg_stores",
          "period": null,
          "status": "no_data",
          "missing": [
            "a deployment of stg_stores in this case"
          ],
          "error": null,
          "result": {}
        },
        "ev_49903753a82a5666": {
          "evidence_id": "ev_49903753a82a5666",
          "kind": "lineage",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "unique_id": "model.dii.fct_daily_revenue",
            "relation_name": "\"snapshot\".\"main\".\"fct_daily_revenue\"",
            "materialized": "table",
            "checksum": "f076cf175951b72eac17c125f6c45f4e3c6b19455ca7aa56dabcd94a78137b07",
            "parents": [
              "model.dii.int_orders_with_store"
            ],
            "upstream": [
              "model.dii.int_orders_with_store",
              "model.dii.stg_orders",
              "model.dii.stg_stores",
              "source.dii.shop.orders",
              "source.dii.shop.stores"
            ],
            "children": [],
            "downstream": [],
            "run": {
              "invocation_id": "01a23328-8e19-7162-b396-ee5e616be518",
              "generated_at": "2026-12-01T19:50:26.660645Z",
              "status": "success",
              "execution_time_s": 0.0618079,
              "message": "Succeeded"
            },
            "row_count_in_snapshot": 2,
            "deployment": {
              "model": "fct_daily_revenue",
              "deployed_at": "2026-11-30T16:45:00+02:00",
              "sql_before": "sql/before/fct_daily_revenue.sql",
              "sql_after": "sql/after/fct_daily_revenue.sql"
            }
          }
        },
        "ev_4a565a954ac32ede": {
          "evidence_id": "ev_4a565a954ac32ede",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10000000,
            "before_rows": 1,
            "after_cents": 10000000,
            "after_rows": 1,
            "effect_cents": 0
          }
        },
        "ev_647edc9c8fb7e50b": {
          "evidence_id": "ev_647edc9c8fb7e50b",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10000000,
                "rows": 400
              },
              "fct_daily_revenue": {
                "cents": 10000000,
                "rows": 1
              }
            }
          }
        },
        "ev_6af06927c3d6671a": {
          "evidence_id": "ev_6af06927c3d6671a",
          "kind": "stage_totals",
          "stage": "all",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "stages": {
              "loaded": {
                "cents": 10000000,
                "rows": 400
              },
              "int_orders_with_store": {
                "cents": 10500000,
                "rows": 420
              },
              "fct_daily_revenue": {
                "cents": 10500000,
                "rows": 1
              }
            }
          }
        },
        "ev_85875efdd3b0c0cf": {
          "evidence_id": "ev_85875efdd3b0c0cf",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10000000,
            "downstream_rows": 400,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 0,
            "duplicated_cents": 0
          }
        },
        "ev_a0e6ff65cfabc94c": {
          "evidence_id": "ev_a0e6ff65cfabc94c",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_a3b9e75964a4618c": {
          "evidence_id": "ev_a3b9e75964a4618c",
          "kind": "model_diff",
          "stage": "fct_daily_revenue",
          "period": null,
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "deployed_at": "2026-11-30T16:45:00+02:00",
            "changed_lines": [
              "+ count(*) as order_count"
            ],
            "join_only": false,
            "unified_diff": "--- before\n+++ after\n@@ -1,5 +1,6 @@\n select\r\n     business_date,\r\n-    sum(net_cents) as net_revenue_cents\r\n+    sum(net_cents) as net_revenue_cents,\r\n+    count(*) as order_count\r\n from {{ ref('int_orders_with_store') }}\r\n group by business_date\r\n"
          }
        },
        "ev_a975e1a097e5119d": {
          "evidence_id": "ev_a975e1a097e5119d",
          "kind": "join_inspection",
          "stage": "int_orders_with_store",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "upstream_cents": 10000000,
            "upstream_rows": 400,
            "downstream_cents": 10500000,
            "downstream_rows": 420,
            "dropped_count": 0,
            "dropped_cents": 0,
            "kept_by_key_cents": {
              "store_id": 0,
              "store_code": 0
            },
            "dropped_sample": [],
            "duplicated_rows": 20,
            "duplicated_cents": 500000
          }
        },
        "ev_aeee204ba0590743": {
          "evidence_id": "ev_aeee204ba0590743",
          "kind": "source_totals",
          "stage": "source",
          "period": "2026-11-23",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "control_cents": 10000000,
            "loaded_cents": 10000000,
            "loaded_rows": 400,
            "gap_cents": 0
          }
        },
        "ev_b7517f309920a5bf": {
          "evidence_id": "ev_b7517f309920a5bf",
          "kind": "version_comparison",
          "stage": "fct_daily_revenue",
          "period": "2026-11-30",
          "status": "ok",
          "missing": [],
          "error": null,
          "result": {
            "before_cents": 10500000,
            "before_rows": 1,
            "after_cents": 10500000,
            "after_rows": 1,
            "effect_cents": 0
          }
        },
        "ev_c6c317866adff457": {
          "evidence_id": "ev_c6c317866adff457",
          "kind": "model_diff",
          "stage": "stg_orders",
          "period": null,
          "status": "no_data",
          "missing": [
            "a deployment of stg_orders in this case"
          ],
          "error": null,
          "result": {}
        }
      },
      "evaluation": {
        "status": "unexplained",
        "delta_cents": 500000,
        "explained_cents": 0,
        "unexplained_cents": 500000,
        "verdicts": []
      },
      "grade": {
        "case_id": "case_007",
        "success": false,
        "diagnosis_correct": false,
        "evidence_sufficient": false,
        "amount_error_cents": 500000,
        "unexplained_cents": 500000,
        "expected_unexplained_cents": 0,
        "missing_named": [],
        "accepted": [],
        "expected": [
          [
            "join_duplication",
            "int_orders_with_store",
            500000
          ]
        ],
        "rejected_claims": 0
      }
    }
  ]
};
