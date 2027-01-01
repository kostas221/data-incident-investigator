"""C4 controlled third-project bundle builder (`jaffle_orders`).

Inspired by `dbt-labs/jaffle_shop_duckdb` order grain (one row per order_id),
adapted explicitly as a controlled synthetic fixture with four scenarios:
  - clean: no pipeline defect
  - fanout: duplicate payment join inflates order revenue
  - dropped_rows: missing payment rows dropped by inner join
  - insufficient_witness: source control unavailable (abstains/partial, no patch)

Onboards strictly via `dii inspect` / `dii register` with zero project-specific
branches in the API, worker, MCP server, or React UI.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import duckdb

Scenario = Literal["clean", "fanout", "dropped_rows", "insufficient_witness"]

_BEFORE_SQL = """select
    o.order_id,
    o.order_date,
    o.amount_cents,
    coalesce(p.paid_cents, 0) as paid_cents
from {{ ref('stg_jaffle_orders') }} as o
left join {{ ref('stg_jaffle_payments') }} as p
    on o.order_id = p.order_id
"""

_AFTER_FANOUT_SQL = """select
    o.order_id,
    o.order_date,
    o.amount_cents,
    coalesce(p.paid_cents, 0) as paid_cents
from {{ ref('stg_jaffle_orders') }} as o
left join {{ ref('stg_jaffle_payments') }} as p
    on o.customer_key = p.customer_key
"""

_AFTER_DROP_SQL = """select
    o.order_id,
    o.order_date,
    o.amount_cents,
    coalesce(p.paid_cents, 0) as paid_cents
from {{ ref('stg_jaffle_orders') }} as o
inner join {{ ref('stg_jaffle_payments') }} as p
    on o.order_id = p.order_id
"""

_METRIC_SQL = """select
    order_date,
    sum(amount_cents) as daily_order_cents
from {{ ref('int_jaffle_orders') }}
group by order_date
"""


def build_jaffle_bundle(target: Path, scenario: Scenario = "fanout") -> Path:
    """Create a complete, self-contained local bundle under `target`."""
    if scenario not in {"clean", "fanout", "dropped_rows", "insufficient_witness"}:
        raise ValueError(f"Unsupported scenario: {scenario!r}")
    target.mkdir(parents=True, exist_ok=True)
    for sub in ("artifacts", "sql/before", "sql/after"):
        (target / sub).mkdir(parents=True, exist_ok=True)

    orders = [
        ("ord_101", "cust_x", "2026-12-20", 4000, "2026-12-20T05:00:00+02:00"),
        ("ord_102", "cust_b", "2026-12-20", 6000, "2026-12-20T05:00:00+02:00"),
        ("ord_103", "cust_a", "2026-12-27", 5000, "2026-12-27T05:00:00+02:00"),
        ("ord_104", "cust_a", "2026-12-27", 7000, "2026-12-27T05:00:00+02:00"),
        ("ord_105", "cust_c", "2026-12-27", 3000, "2026-12-27T05:00:00+02:00"),
    ]
    payments = [
        ("ord_101", "cust_x", 4000),
        ("ord_102", "cust_b", 6000),
        ("ord_103", "cust_a", 5000),
        ("ord_104", "cust_a", 7000),
    ]
    if scenario != "dropped_rows":
        payments.append(("ord_105", "cust_c", 3000))
    if scenario == "dropped_rows":
        # Ensure ord_105 has no payment match while clean/fanout have all orders.
        pass

    after_sql = (
        _BEFORE_SQL
        if scenario == "clean"
        else _AFTER_FANOUT_SQL
        if scenario in {"fanout", "insufficient_witness"}
        else _AFTER_DROP_SQL
    )

    spec = {
        "schema_version": 1,
        "project_id": "jaffle_orders",
        "dbt_project": "jaffle_shop_adapted",
        "metric": "daily_order_cents",
        "currency": "EUR",
        "timezone": "Europe/Athens",
        "period_column": "order_date",
        "amount_column": "amount_cents",
        "business_key": ["order_id"],
        "expected_relation": "main.stg_jaffle_orders",
        "observed_relation": "main.int_jaffle_orders",
        "metric_relation": "main.fct_jaffle_daily",
        "metric_amount_column": "daily_order_cents",
        "contract": "preserve_one_row_date_and_amount_per_eligible_order",
        "eligible_rows": "all_rows_in_expected_relation",
        "model_inputs": ["main.stg_jaffle_orders", "main.stg_jaffle_payments"],
        "loaded_relation": "raw.jaffle_orders",
        "loaded_at_column": "loaded_at",
        "source_relation": None if scenario == "insufficient_witness" else "control.jaffle_daily",
        "source_recorded_at_column": "recorded_at",
        "source_count_column": "order_count",
    }

    snapshot = target / "snapshot.duckdb"
    if snapshot.exists():
        snapshot.unlink()
    with duckdb.connect(str(snapshot)) as db:
        db.execute("SET TimeZone = 'UTC'")
        db.execute("CREATE SCHEMA raw")
        db.execute("CREATE SCHEMA control")
        db.execute(
            "CREATE TABLE raw.jaffle_orders (order_id VARCHAR, customer_key VARCHAR, order_date DATE, amount_cents BIGINT, loaded_at TIMESTAMPTZ)"
        )
        db.executemany("INSERT INTO raw.jaffle_orders VALUES (?,?,?,?,?)", orders)
        db.execute("CREATE TABLE main.stg_jaffle_orders AS SELECT order_id, customer_key, order_date, amount_cents FROM raw.jaffle_orders")
        db.execute("CREATE TABLE main.stg_jaffle_payments (order_id VARCHAR, customer_key VARCHAR, paid_cents BIGINT)")
        db.executemany("INSERT INTO main.stg_jaffle_payments VALUES (?,?,?)", payments)
        if scenario != "insufficient_witness":
            db.execute(
                "CREATE TABLE control.jaffle_daily (order_date DATE, daily_order_cents BIGINT, order_count BIGINT, recorded_at TIMESTAMPTZ)"
            )
            db.executemany(
                "INSERT INTO control.jaffle_daily VALUES (?,?,?,?)",
                [
                    ("2026-12-20", 10000, 2, "2026-12-28T06:00:00+02:00"),
                    ("2026-12-27", 15000, 3, "2026-12-28T06:00:00+02:00"),
                ],
            )
        rendered_before = (
            _BEFORE_SQL.replace("{{ ref('stg_jaffle_orders') }}", "main.stg_jaffle_orders")
            .replace("{{ ref('stg_jaffle_payments') }}", "main.stg_jaffle_payments")
        )
        rendered_after = (
            after_sql.replace("{{ ref('stg_jaffle_orders') }}", "main.stg_jaffle_orders")
            .replace("{{ ref('stg_jaffle_payments') }}", "main.stg_jaffle_payments")
        )
        db.execute(f"CREATE TABLE main.int_jaffle_orders AS {rendered_after}")
        # Historical publication: prior period reflects deployed `before` SQL;
        # current period reflects the newly deployed `after` SQL.
        db.execute(f"""
            CREATE TABLE main.fct_jaffle_daily AS
            SELECT order_date, sum(amount_cents) AS daily_order_cents
            FROM ({rendered_before}) AS _b
            WHERE order_date = DATE '2026-12-20'
            GROUP BY order_date
            UNION ALL
            SELECT order_date, sum(amount_cents) AS daily_order_cents
            FROM main.int_jaffle_orders
            WHERE order_date = DATE '2026-12-27'
            GROUP BY order_date
        """)
        baseline_cents, observed_cents = [
            int(
                db.execute(
                    "SELECT daily_order_cents FROM main.fct_jaffle_daily WHERE order_date = ?", [d]
                ).fetchone()[0]
            )
            for d in ("2026-12-20", "2026-12-27")
        ]

    (target / "spec.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    (target / "metric.sql").write_text(_METRIC_SQL, encoding="utf-8")
    (target / "sql/before/int_jaffle_orders.sql").write_text(_BEFORE_SQL, encoding="utf-8")
    (target / "sql/after/int_jaffle_orders.sql").write_text(after_sql, encoding="utf-8")

    inv_id = f"jaffle-{scenario}-v1"
    generated_at = "2026-12-28T06:30:00+02:00"
    observed_at = "2026-12-28T08:00:00+02:00"
    deployed_at = "2026-12-26T18:00:00+02:00"
    nodes = {}
    for rel in (
        "main.stg_jaffle_orders",
        "main.stg_jaffle_payments",
        "main.int_jaffle_orders",
        "main.fct_jaffle_daily",
    ):
        schema, name = rel.split(".")
        nodes[f"model.jaffle_shop_adapted.{name}"] = {
            "relation_name": f'"memory"."{schema}"."{name}"',
        }
    manifest = {
        "metadata": {"invocation_id": inv_id},
        "nodes": nodes,
        "parent_map": {
            "model.jaffle_shop_adapted.int_jaffle_orders": [
                "model.jaffle_shop_adapted.stg_jaffle_orders",
                "model.jaffle_shop_adapted.stg_jaffle_payments",
            ],
            "model.jaffle_shop_adapted.fct_jaffle_daily": [
                "model.jaffle_shop_adapted.int_jaffle_orders",
            ],
        },
    }
    run_results = {
        "metadata": {"invocation_id": inv_id, "generated_at": generated_at},
        "results": [{"unique_id": uid, "status": "success"} for uid in sorted(nodes)],
    }
    case = {
        "case_id": f"J_{scenario.upper()}",
        "snapshot": "snapshot.duckdb",
        "observed_at": observed_at,
        "publication_mode": "historical_published",
        "source_control_available": scenario != "insufficient_witness",
        "alert": {
            "metric": "daily_order_cents",
            "stage": "fct_jaffle_daily",
            "baseline_period": "2026-12-20",
            "current_period": "2026-12-27",
            "baseline_cents": baseline_cents,
            "observed_cents": observed_cents,
            "delta_cents": observed_cents - baseline_cents,
        },
        "deployments": [
            {
                "model": "int_jaffle_orders",
                "deployed_at": deployed_at,
                "sql_before": "sql/before/int_jaffle_orders.sql",
                "sql_after": "sql/after/int_jaffle_orders.sql",
            }
        ],
        "run": {"invocation_id": inv_id, "generated_at": generated_at},
    }
    (target / "artifacts/manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (target / "artifacts/run_results.json").write_text(json.dumps(run_results, indent=2) + "\n", encoding="utf-8")
    (target / "case.json").write_text(json.dumps(case, indent=2) + "\n", encoding="utf-8")
    return target
