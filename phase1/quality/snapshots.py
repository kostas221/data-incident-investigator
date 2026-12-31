"""Protocol 2. Materialize raw fixtures without importing the grader or the analyzer."""

import json
import shutil
import tempfile
from pathlib import Path

import duckdb

from artifacts import lock_entries
from contracts import ProjectSpec
from dii_v1_1_kit.dbt_sandbox import isolated_dbt_env, run_dbt
from invoice_demo import load_snapshot
from remediation import stage

ROOT = Path(__file__).resolve().parents[1] / "runs" / "evaluation-v2"
# Baseline/current rows, independent source controls, published KPI pair, deployment.
# Shop suffix ! denotes stale store code. Invoice keys are (ledger, invoice).
SHOP = {
    "S01": ({"a": 1000}, {"b": 700}, (1000, 700), (1000, 700), "same"),
    "S02": ({"a": 1000}, {"b": 600, "c!": 400}, (1000, 1000), (1000, 600), "join"),
    "S03": (
        {"a": 1000},
        {"b": 500, "c!": 100, "d!": 200},
        (1000, 800),
        (1000, 500),
        "join",
    ),
    "S04": ({"a": 1000}, {"b": 450, "c!": 250}, None, (1000, 450), "join"),
    "S05": ({"a": 1000}, {"b": 350, "c": 650}, (1000, 1000), (1000, 1000), "offset"),
    "S06": ({"a": 1000}, {"b": 1000, "c": 0}, (1000, 1000), (1000, 1000), "null"),
    "S07": (
        {"a": 800, "x!": 200},
        {"b": 800, "c!": 100},
        (1000, 900),
        (800, 800),
        "join",
    ),
    "S08": ({"a": 1000}, {"b": 1250}, (1000, 1250), (1000, 1250), "same"),
}
INVOICES = {
    "I01": ([("n", "a", 1000)], [("n", "b", 850)], (1000, 850), (1000, 850), "same"),
    "I02": (
        [("n", "a", 1000)],
        [("n", "b", 300), ("s", "b", 700)],
        (1000, 1000),
        (1000, 2000),
        "join",
    ),
    "I03": (
        [("n", "a", 1000)],
        [("n", "b", 300), ("s", "b", 500)],
        (1000, 800),
        (1000, 1600),
        "join",
    ),
    "I04": (
        [("n", "a", 1000)],
        [("n", "b", 200), ("s", "b", 500)],
        None,
        (1000, 1400),
        "join",
    ),
    "I05": (
        [("n", "a", 1000)],
        [("n", "b", 1000)],
        (1000, 1000),
        (1000, 1000),
        "split",
    ),
    "I06": (
        [("n", "a", 1000)],
        [("n", "b", 600), ("n", "b", 600)],
        (1000, 600),
        (1000, 1200),
        "same",
    ),
    "I07": (
        [("n", "a", 1000)],
        [("n", "b", 550), ("n", "c", 450)],
        (1000, 1000),
        (1000, 1000),
        "offset",
    ),
    "I08": (
        [("n", "a", 700), ("n", "x", 100), ("s", "x", 200)],
        [("n", "b", 200), ("s", "b", 300), ("n", "c", 400)],
        (1000, 900),
        (1300, 1400),
        "join",
    ),
}
CASES = SHOP | INVOICES


def seed(snapshot, uid, days, cases):
    before, after, totals, _, variant = cases[uid]
    controls = [
        [day, total, len(set(rows)), days[1] + "T18:00:00Z"]
        for day, total, rows in zip(days, totals or (), (before, after))
    ]
    if uid.startswith("I"):
        invoices, payments = [], []
        for day, rows in zip(days, (before, after)):
            for ledger, key, amount in rows:
                invoices.append(
                    [ledger, uid + key, day, amount, "posted", day + "T08:00:00Z"]
                )
            for ledger, key, amount in sorted(set(rows)):
                parts = (300, 700) if variant == "split" and key == "b" else (amount,)
                for i, paid in enumerate(parts):
                    payments.append(
                        [
                            ledger,
                            uid + key,
                            uid + key + ledger + str(i),
                            paid,
                            "settled",
                            day + "T10:00:00Z",
                        ]
                    )
        load_snapshot(
            snapshot, {"invoices": invoices, "payments": payments, "control": controls}
        )
        return
    with duckdb.connect(
        str(snapshot), config={"storage_compatibility_version": "v1.4.0"}
    ) as db:
        db.execute("""
            create schema raw;
            create schema source_control;
            create table raw.stores(store_id integer, store_code varchar, store_name varchar, region varchar);
            insert into raw.stores values (1,'active','Athens','GR');
            create table raw.orders(order_id varchar, store_id integer, store_code varchar,
                ordered_at timestamptz, status varchar, gross_cents bigint, refund_cents bigint, _loaded_at timestamptz);
            create table source_control.daily_totals(business_date date, net_revenue_cents bigint,
                order_count bigint, recorded_at timestamptz, recorded_by varchar);
        """)
        for day, rows in zip(days, (before, after)):
            for key, amount in rows.items():
                db.execute(
                    "insert into raw.orders values (?,1,?,?,'completed',?,0,?)",
                    [
                        uid + key[0],
                        "legacy" if key.endswith("!") else "active",
                        day + "T06:00:00Z",
                        amount,
                        day + "T07:00:00Z",
                    ],
                )
        for row in controls:
            db.execute(
                "insert into source_control.daily_totals values (?,?,?,?,'ledger')", row
            )


def deploy(uid, original, root, cases):
    variant = cases[uid][-1]
    if variant == "compound":
        # Independent amount drift survives restoring the join.
        joined = (
            (root / "invoice_id_only.sql").read_text()
            if uid.startswith("I")
            else original.replace(
                "o.store_id = s.store_id", "o.store_code = s.store_code"
            )
        )
        return deploy(uid, joined, root, {uid: ("offset",)})
    if variant == "shift":
        key, day = (
            ("o.order_id", "business_date")
            if uid.startswith("S")
            else ("i.invoice_id", "invoice_date")
        )
        col = key[:2] + day
        return original.replace(
            col + ",",
            f"case when {key} = '{uid}c' then {col} - 7 else {col} end as {day},",
        )
    if variant == "join":
        if uid.startswith("I"):
            return (root / "invoice_id_only.sql").read_text()
        return original.replace(
            "o.store_id = s.store_id", "o.store_code = s.store_code"
        )
    if variant == "null":
        return original.replace(
            "o.business_date,",
            f"case when o.order_id = '{uid}c' then null else o.business_date end as business_date,",
        )
    if variant == "offset":
        key, amount = (
            ("o.order_id", "net_cents")
            if uid.startswith("S")
            else ("i.invoice_id", "invoice_cents")
        )
        col = key[:2] + amount
        return original.replace(
            col + ",",
            f"{col} + case {key} when '{uid}b' then 1 when '{uid}c' then -1 else 0 end as {amount},",
        )
    return original


def build(uid, folder, cases=CASES, periods=None):
    days = (
        ("2026-09-01", "2026-09-08")
        if uid.startswith("S")
        else ("2026-10-01", "2026-10-08")
    )
    days = periods or days
    b, c = cases[uid][3]
    mode = "republished_new_sql" if uid in ("S07", "I08") else "historical_published"
    with isolated_dbt_env() as (tmp, env):
        project, _ = stage("shop" if uid.startswith("S") else "invoices-b01", tmp)
        spec_path = tmp / ("shop.json" if uid.startswith("S") else "project.json")
        spec = ProjectSpec.load(spec_path.read_bytes())
        model = spec.observed_relation.split(".")[1]
        metric = spec.metric_relation.split(".")[1]
        sql = project / "models" / (model + ".sql")
        before = sql.read_text(encoding="utf-8")
        sql.write_text(deploy(uid, before, tmp, cases), encoding="utf-8")
        snapshot = tmp / "snapshot.duckdb"
        seed(snapshot, uid, days, cases)
        shutil.copyfile(project / "profiles.yml", tmp / "profiles/profiles.yml")
        env["DII_DUCKDB_PATH"] = str(snapshot)
        code, log = run_dbt(project, env, "run")
        if code:
            raise RuntimeError(log[-2000:])
        target = tmp / "target"
        meta = json.loads((target / "run_results.json").read_bytes())["metadata"]
        case = {
            "case_id": uid,
            "publication_mode": mode,
            "observed_at": days[1] + "T21:00:00Z",
            "snapshot": snapshot.name,
            "source_control_available": cases[uid][2] is not None,
            "alert": {
                "metric": spec.metric,
                "stage": metric,
                "baseline_period": days[0],
                "current_period": days[1],
                "baseline_cents": b,
                "observed_cents": c,
                "delta_cents": c - b,
            },
            "run": {
                k: meta[k] for k in ("invocation_id", "generated_at", "dbt_version")
            },
            "deployments": [
                {
                    "model": model,
                    "deployed_at": days[1] + "T01:00:00Z",
                    "sql_before": "sql/before/" + sql.name,
                    "sql_after": "sql/after/" + sql.name,
                }
            ],
        }
        (folder / "artifacts").mkdir()
        for name in ("manifest.json", "run_results.json"):
            shutil.copyfile(target / name, folder / "artifacts" / name)
        for version in ("before", "after"):
            (folder / "sql" / version).mkdir(parents=True)
        (folder / "sql/before" / sql.name).write_text(before, encoding="utf-8")
        shutil.copyfile(sql, folder / "sql/after" / sql.name)
        shutil.copyfile(snapshot, folder / snapshot.name)
        shutil.copyfile(spec_path, folder / "spec.json")
        shutil.copyfile(project / "models" / (metric + ".sql"), folder / "metric.sql")
        (folder / "case.json").write_text(json.dumps(case, indent=2))
        inputs = lock_entries(folder, folder / "spec.json", folder / "metric.sql")
        lock = {"schema_version": 1, "publication_mode": mode, "inputs": inputs}
        (folder / "lock.json").write_text(json.dumps(lock, indent=2))


def materialize(root=ROOT, cases=CASES, periods=None):
    root.mkdir(exist_ok=True, parents=True)
    for uid in cases:
        if not (root / uid).exists():
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                folder = Path(tmp) / uid
                folder.mkdir()
                build(uid, folder, cases, periods)
                folder.rename(root / uid)


if __name__ == "__main__":
    materialize()
