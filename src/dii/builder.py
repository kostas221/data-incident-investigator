"""Scenario builder.

Takes a spec (seed + description of the change) and writes a self-contained case:

    cases/<case_id>/
        snapshot.duckdb          raw + source_control + dbt models, as known at observed_at
        case.json                the alert and run metadata (what an investigator sees)
        sql/before/<model>.sql   model SQL before the deployment
        sql/after/<model>.sql    model SQL that produced the snapshot
        artifacts/manifest.json, artifacts/run_results.json
    solutions/<case_id>.json     the known answer, kept outside the case directory

Order of operations matters: the independent source control totals are computed
from the generated source truth *before* any load filtering or transformation.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb

from dii.snapshot import open_readonly

ROOT = Path(__file__).resolve().parents[2]
DBT_PROJECT = ROOT / "dbt_project"
VARIANTS = ROOT / "scenarios" / "sql_variants"
SPECS = ROOT / "scenarios" / "specs"
CASES = ROOT / "cases"
SOLUTIONS = ROOT / "solutions"

BUSINESS_TZ = ZoneInfo("Europe/Athens")
# dbt v2's bundled DuckDB driver reads storage versions up to v1.4.
STORAGE_COMPAT = "v1.4.0"


@dataclass(frozen=True)
class Order:
    order_id: str
    store_id: int
    store_code: str
    ordered_at: datetime  # UTC
    status: str
    gross_cents: int
    refund_cents: int
    loaded_at: datetime  # UTC

    @property
    def business_date(self) -> date:
        return self.ordered_at.astimezone(BUSINESS_TZ).date()

    @property
    def counts(self) -> bool:
        return self.status == "completed"

    @property
    def net_cents(self) -> int:
        return self.gross_cents - self.refund_cents


def old_code(store_id: int) -> str:
    return f"GR-{store_id:03d}"


def new_code(store_id: int) -> str:
    return f"GR-{100 + store_id:03d}"


def split_exact(rng: random.Random, total: int, n: int) -> list[int]:
    """n positive integers that sum exactly to total."""
    weights = [rng.uniform(0.2, 1.8) for _ in range(n)]
    scale = total / sum(weights)
    parts = [max(1, int(w * scale)) for w in weights]
    parts[-1] += total - sum(parts)
    assert sum(parts) == total and min(parts) > 0
    return parts


def random_instant(rng: random.Random, day: date) -> datetime:
    """A random instant within the Europe/Athens business day, returned in UTC."""
    local_midnight = datetime.combine(day, time(0), tzinfo=BUSINESS_TZ)
    instant = local_midnight + timedelta(seconds=rng.randrange(24 * 3600))
    return instant.astimezone(timezone.utc)


def generate_orders(spec: dict, rng: random.Random, observed_at: datetime | None = None) -> list[Order]:
    """Segments may set `loaded_late_hours`: their rows reach the warehouse that many hours AFTER
    observed_at, so the snapshot lacks them while the independent source total includes them."""
    recoded = spec.get("recoded_stores") or {}
    recoded_ids = set(recoded.get("store_ids", []))
    recoded_from = date.fromisoformat(recoded["effective_date"]) if recoded else None

    def code_at(store_id: int, day: date) -> str:
        if store_id in recoded_ids and day >= recoded_from:
            return new_code(store_id)
        return old_code(store_id)

    orders: list[Order] = []
    seq = 0
    for day_spec in spec["days"]:
        day = date.fromisoformat(day_spec["date"])
        for seg in day_spec["segments"]:
            store_ids = seg["store_ids"]
            late_hours = seg.get("loaded_late_hours")
            if late_hours and observed_at is None:
                raise ValueError("loaded_late_hours needs observed_at")
            n_counted = max(len(store_ids) * 20, seg["net_cents"] // 25_000)
            nets = split_exact(rng, seg["net_cents"], n_counted)
            # Noise orders that the metric must ignore.
            noise = [("cancelled", rng.randint(1_000, 40_000)) for _ in range(n_counted // 15)]
            noise += [("pending", rng.randint(1_000, 40_000)) for _ in range(n_counted // 25)]
            rows = [("completed", net) for net in nets] + noise
            for status, net in rows:
                seq += 1
                store_id = rng.choice(store_ids)
                refund = 0
                if status == "completed" and rng.random() < 0.08:
                    refund = rng.randint(100, 5_000)
                ordered_at = random_instant(rng, day)
                loaded_at = ordered_at + timedelta(minutes=rng.randint(2, 90))  # same RNG stream either way
                if late_hours:
                    loaded_at = observed_at + timedelta(hours=late_hours, minutes=rng.randint(1, 59))
                orders.append(
                    Order(
                        order_id=f"o{seq:07d}",
                        store_id=store_id,
                        store_code=code_at(store_id, day),
                        ordered_at=ordered_at,
                        status=status,
                        gross_cents=net + refund,
                        refund_cents=refund,
                        loaded_at=loaded_at,
                    )
                )
    return orders


def control_totals(orders: list[Order], days: list[str]) -> list[tuple[date, int, int]]:
    """Independent totals per business day, computed from source truth in Python (not SQL on raw)."""
    out = []
    for d in days:
        day = date.fromisoformat(d)
        counted = [o for o in orders if o.counts and o.business_date == day]
        out.append((day, sum(o.net_cents for o in counted), len(counted)))
    return out


def write_raw(db_path: Path, spec: dict, orders: list[Order], observed_at: datetime) -> None:
    con = duckdb.connect(str(db_path), config={"storage_compatibility_version": STORAGE_COMPAT})
    try:
        con.execute("set TimeZone = 'UTC'")
        con.execute("create schema raw")
        con.execute("create schema source_control")
        con.execute(
            "create table raw.stores (store_id integer, store_code varchar, store_name varchar, region varchar)"
        )
        regions = ["Attica", "Central Macedonia", "Crete", "Western Greece"]
        con.executemany(
            "insert into raw.stores values (?, ?, ?, ?)",
            [
                (sid, old_code(sid), f"Store {sid:02d}", regions[sid % len(regions)])
                for sid in range(1, spec["store_count"] + 1)
            ]
            # A store registered twice in the dimension (same id and code): a JOIN on it fans out.
            + [(sid, old_code(sid), f"Store {sid:02d} (registered twice)", regions[sid % len(regions)])
               for sid in spec.get("duplicate_store_rows", [])],
        )
        con.execute(
            """create table raw.orders (
                order_id varchar, store_id integer, store_code varchar, ordered_at timestamptz,
                status varchar, gross_cents bigint, refund_cents bigint, _loaded_at timestamptz)"""
        )
        known = [o for o in orders if o.loaded_at <= observed_at]
        con.executemany(
            "insert into raw.orders values (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (o.order_id, o.store_id, o.store_code, o.ordered_at, o.status,
                 o.gross_cents, o.refund_cents, o.loaded_at)
                for o in known
            ],
        )
        if spec.get("source_control", True):
            con.execute(
                """create table source_control.daily_totals (
                    business_date date, net_revenue_cents bigint, order_count bigint,
                    recorded_at timestamptz, recorded_by varchar)"""
            )
            recorded_at = observed_at - timedelta(hours=1)
            con.executemany(
                "insert into source_control.daily_totals values (?, ?, ?, ?, 'shop-system ledger export')",
                [(d, cents, n, recorded_at) for d, cents, n in control_totals(orders, spec["periods"].values())],
            )
    finally:
        con.close()


def dbt_executable() -> str:
    exe_dir = Path(sys.executable).parent
    for name in ("dbt.exe", "dbt"):
        if (exe_dir / name).exists():
            return str(exe_dir / name)
    found = shutil.which("dbt")
    if not found:
        raise RuntimeError("dbt v2 CLI not found; run `uv sync`")
    return found


def run_dbt(db_path: Path, spec: dict, case_dir: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="dii_dbt_") as tmp:
        project = Path(tmp) / "project"
        shutil.copytree(DBT_PROJECT, project, ignore=shutil.ignore_patterns("target", "logs"))
        for change in spec["changes"]:
            model_file = project / "models" / f"{change['model']}.sql"
            before = model_file.read_text(encoding="utf-8")
            after = (VARIANTS / change["model"] / f"{change['after']}.sql").read_text(encoding="utf-8")
            for kind, text in (("before", before), ("after", after)):
                out = case_dir / "sql" / kind / f"{change['model']}.sql"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text, encoding="utf-8")
            model_file.write_text(after, encoding="utf-8")

        env = {**os.environ, "DII_DUCKDB_PATH": str(db_path), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
        proc = subprocess.run(
            [dbt_executable(), "run", "--project-dir", str(project), "--profiles-dir", str(project)],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"dbt run failed for {spec['case_id']}:\n{proc.stdout}\n{proc.stderr}")

        artifacts = case_dir / "artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        for name in ("manifest.json", "run_results.json"):
            shutil.copy2(project / "target" / name, artifacts / name)


def write_case_json(case_dir: Path, spec: dict, observed_at: datetime) -> dict:
    run_results = json.loads((case_dir / "artifacts" / "run_results.json").read_text(encoding="utf-8"))
    base, cur = spec["periods"]["baseline"], spec["periods"]["current"]
    with open_readonly(case_dir / "snapshot.duckdb") as con:
        values = dict(
            con.execute(
                "select cast(business_date as varchar), net_revenue_cents from main.fct_daily_revenue"
                " where business_date in (?, ?)",
                [date.fromisoformat(base), date.fromisoformat(cur)],
            ).fetchall()
        )
    alert = {
        "metric": spec["metric"],
        "stage": "fct_daily_revenue",
        "baseline_period": base,
        "current_period": cur,
        "baseline_cents": values[base],
        "observed_cents": values[cur],
        "delta_cents": values[cur] - values[base],
    }
    expected = spec.get("expected_alert")
    if expected and (alert["baseline_cents"], alert["observed_cents"]) != (
        expected["baseline_cents"], expected["observed_cents"]
    ):
        raise AssertionError(f"{spec['case_id']}: alert {alert} != expected {expected}")

    case = {
        "case_id": spec["case_id"],
        "alert": alert,
        "observed_at": observed_at.isoformat(),
        "snapshot": "snapshot.duckdb",
        "run": {
            "invocation_id": run_results["metadata"]["invocation_id"],
            "dbt_version": run_results["metadata"]["dbt_version"],
            "generated_at": run_results["metadata"]["generated_at"],
        },
        "deployments": [
            {
                "model": c["model"],
                "deployed_at": c["deployed_at"],
                "sql_before": f"sql/before/{c['model']}.sql",
                "sql_after": f"sql/after/{c['model']}.sql",
            }
            for c in spec["changes"]
        ],
        "source_control_available": bool(spec.get("source_control", True)),
    }
    (case_dir / "case.json").write_text(json.dumps(case, indent=2), encoding="utf-8")
    return case


def build_case(spec_path: Path, cases_dir: Path = CASES, solutions_dir: Path = SOLUTIONS) -> Path:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    observed_at = datetime.fromisoformat(spec["observed_at"]).astimezone(timezone.utc)
    rng = random.Random(spec["seed"])

    case_dir = cases_dir / spec["case_id"]
    if case_dir.exists():
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True)
    db_path = case_dir / "snapshot.duckdb"

    orders = generate_orders(spec, rng, observed_at)
    write_raw(db_path, spec, orders, observed_at)  # control totals recorded here, before dbt
    run_dbt(db_path, spec, case_dir)
    write_case_json(case_dir, spec, observed_at)

    solutions_dir.mkdir(parents=True, exist_ok=True)
    (solutions_dir / f"{spec['case_id']}.json").write_text(
        json.dumps({"case_id": spec["case_id"], "spec": spec_path.name, **spec["solution"]}, indent=2),
        encoding="utf-8",
    )
    return case_dir


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build incident cases from specs.")
    parser.add_argument("specs", nargs="*", type=Path, help="spec files (default: all in scenarios/specs)")
    args = parser.parse_args(argv)
    for spec_path in args.specs or sorted(SPECS.glob("*.json")):
        case_dir = build_case(spec_path)
        alert = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))["alert"]
        print(f"{case_dir.name}: {alert['baseline_cents'] / 100:,.2f} -> {alert['observed_cents'] / 100:,.2f} EUR")


if __name__ == "__main__":
    main()
