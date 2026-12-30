"""Verify the frozen P5 answer key from raw orders and materialized report totals."""

import json
from collections import Counter
from pathlib import Path

from dii.eval import select_cases
from dii.snapshot import open_readonly


ROOT = Path(__file__).resolve().parents[1]


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def projected(family, stores, order_count, previous):
    total = sum(stores.values())
    return {
        "report_cohort_filter": lambda: total - stores.get(3, 0),
        "row_net_fee": lambda: total - 125 * order_count,
        "report_quantization": lambda: total - total % 100_000,
        "period_accumulation": lambda: previous + total,
        "aggregate_value_dedup": lambda: sum(set(stores.values())),
        "store_average_as_total": lambda: total // len(stores),
    }[family]()


def verify_case(spec):
    case_id = spec["case_id"]
    directory = ROOT / "cases" / case_id
    case = json_file(directory / "case.json")
    answer = json_file(ROOT / "solutions" / f"{case_id}.json")
    for key, value in spec["solution"].items():
        if answer.get(key) != value:
            raise ValueError(f"{case_id}: solution artifact differs from its spec")
    periods = [spec["periods"][side] for side in ("baseline", "current")]
    loaded, expected_dashboard, actual_dashboard = [], [], []
    with open_readonly(directory / case["snapshot"]) as con:
        has_control = bool(con.execute(
            "select count(*) from information_schema.tables "
            "where table_schema = 'source_control' and table_name = 'daily_totals'"
        ).fetchone()[0])
        if has_control != spec["source_control"] or has_control != case["source_control_available"]:
            raise ValueError(f"{case_id}: incorrect source control availability")
        for day in periods:
            rows = con.execute(
                "select store_id, sum(gross_cents - refund_cents), count(*) from raw.orders "
                "where status = 'completed' and cast(timezone('Europe/Athens', ordered_at) as date) = ? "
                "group by store_id",
                [day],
            ).fetchall()
            amounts = {store: cents for store, cents, _ in rows}
            total = sum(amounts.values())
            expected_dashboard.append(projected(spec["family"], amounts, sum(row[2] for row in rows),
                                                sum(loaded)))
            loaded.append(total)
            actual_dashboard.append(con.execute(
                "select net_revenue_cents from main.fct_daily_revenue where business_date = ?", [day]
            ).fetchone()[0])
            if has_control:
                control = con.execute(
                    "select net_revenue_cents from source_control.daily_totals where business_date = ?", [day]
                ).fetchone()[0]
                if total != control:
                    raise ValueError(f"{case_id}: unexpected load difference on {day}")

    alert = case["alert"]
    frozen_alert = spec["expected_alert"]
    if not (actual_dashboard == expected_dashboard ==
            [alert["baseline_cents"], alert["observed_cents"]] ==
            [frozen_alert["baseline_cents"], frozen_alert["observed_cents"]]):
        raise ValueError(f"{case_id}: raw oracle, collected report and declared alert differ")
    source_delta = loaded[1] - loaded[0]
    pipeline_delta = actual_dashboard[1] - actual_dashboard[0] - source_delta
    expected = {}
    if has_control and source_delta:
        expected["source_change", "source"] = source_delta
    if pipeline_delta:
        expected["pipeline_change", spec["changes"][0]["model"]] = pipeline_delta
    accepted = {(c["claim_type"], c["stage"]): c["amount_cents"] for c in answer["causes"]}
    missing = [] if has_control else ["source_control.daily_totals"]
    residual = 0 if has_control else source_delta
    if (expected != accepted or len(accepted) != len(answer["causes"])
            or missing != answer["expected_missing"] or residual != answer["unexplained_cents"]
            or sum(expected.values()) + residual != alert["delta_cents"]):
        raise ValueError(f"{case_id}: raw arithmetic differs from frozen key")


if __name__ == "__main__":
    specs = select_cases("eval", None)
    groups = Counter(spec["family"] for spec in specs)
    if len(groups) != 6 or set(groups.values()) != {4}:
        raise SystemExit(f"Unexpected P5 case distribution: {groups}")
    for spec in specs:
        verify_case(spec)
    print(f"Verified the raw arithmetic, dashboard and frozen answer key for {len(specs)} cases")
