"""Offline discovery harness. Policies receive only an alert and scoped tool observations."""

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

from artifacts import lock_entries
from contracts import ProjectSpec
from investigation import route_investigation
from quality.cases import input_digest
from quality.discovery import DAYS, FOLDER, SCENARIOS
from quality.snapshots import materialize

HERE = Path(__file__).parent


def tools(folder, spec, role, log):
    relation = spec.expected_relation if role == "data" else spec.observed_relation
    cols = ", ".join((*spec.business_key, spec.period_column, spec.amount_column))
    keys = ", ".join(spec.business_key)
    queries = {
        "signatures": f"select {keys}, hash({spec.period_column},{spec.amount_column}) from {relation} order by all",
        "rows": f"select {cols} from {relation} order by all",
        "daily": f"select {spec.period_column},sum({spec.amount_column}),count(*) from {relation} group by 1 order by 1",
    }
    if role == "data":
        queries["control"] = (
            f"select {spec.period_column},{spec.metric_amount_column},{spec.source_count_column} from {spec.source_relation} order by 1"
        )

    def query(name, selected=None):
        if name not in queries or name in log or len(log) >= 4:
            raise ValueError("Unavailable or repeated discovery tool")
        sql = queries[name]
        args = []
        if name == "rows":
            if (
                not selected
                or len(selected) > 32
                or any(len(k) != len(spec.business_key) for k in selected)
            ):
                raise ValueError("Expected a bounded set of business keys")
            predicate = " AND ".join(f"{key}=?" for key in spec.business_key)
            sql = (
                f"select {cols} from {relation} where "
                + " OR ".join(f"({predicate})" for _ in selected)
                + " order by all"
            )
            args = [v for k in selected for v in k]
        log.append(name)
        with duckdb.connect(
            str(folder / "snapshot.duckdb"),
            read_only=True,
            config={"enable_external_access": False},
        ) as db:
            return json.loads(json.dumps(db.execute(sql, args).fetchall(), default=str))

    return query


def data_agent(alert, query):
    control = query("control")
    staged = query("daily")
    verified = control == staged and [r[0] for r in staged] == [
        alert["baseline_period"],
        alert["current_period"],
    ]
    return {
        "source": staged[1][1] - staged[0][1] if verified else None,
        "control": "verified" if verified else "mismatch" if control else "missing",
        "signatures": query("signatures"),
    }


def pipeline_agent(alert, query):
    daily = query("daily")
    if {r[0]: r[1] for r in daily}.get(alert["current_period"]) != alert[
        "observed_cents"
    ]:
        raise ValueError("Published KPI mismatch")
    return query("signatures")


def reconcile(alert, expected, actual):
    observed = defaultdict(list)
    for *key, day, value in actual:
        observed[tuple(key)].append((day, value))
    changes = {}
    impact = 0
    current = alert["current_period"]
    for *key, day, value in expected:
        matches = observed.pop(tuple(key), [])
        if matches == [(day, value)]:
            continue
        reason = (
            "missing"
            if not matches
            else "fanout"
            if len(matches) > 1
            else "date"
            if matches[0][0] != day
            else "amount"
        )
        changes["/".join(key)] = reason
        impact += sum(v for d, v in matches if d == current) - (
            value if day == current else 0
        )
    if observed:
        raise ValueError("Unmatched or duplicate upstream keys require review")
    return impact, changes


def verified_input(uid):
    frozen = json.loads((HERE / "discovery.inputs.json").read_bytes())
    if uid not in SCENARIOS:
        raise ValueError("Unknown input")
    folder = FOLDER / uid
    spec_path = folder / "spec.json"
    lock = json.loads((folder / "lock.json").read_bytes())
    if (
        lock_entries(folder, spec_path, folder / "metric.sql") != lock["inputs"]
        or input_digest(folder) != frozen[uid]
    ):
        raise ValueError("Discovery input changed")
    spec = ProjectSpec.load(spec_path.read_bytes())
    alert = json.loads((folder / "case.json").read_bytes())["alert"]
    return folder, spec, alert


def explore(uid, mode="auto", data=data_agent, pipeline=pipeline_agent, join=reconcile):
    folder, spec, alert = verified_input(uid)
    choice = route_investigation({"requires_discovery": True}, mode, team_enabled=True)
    if choice.route == "rules":
        return {"decision": "abstain", "reason": "uncollected_evidence"}
    log = {"data": [], "pipeline": []}
    source = tools(folder, spec, "data", log["data"])
    output = tools(folder, spec, "pipeline", log["pipeline"])
    if choice.route == "team":
        with ThreadPoolExecutor(2) as pool:
            left = pool.submit(data, dict(alert), source)
            right = pool.submit(pipeline, dict(alert), output)
            packet, actual = left.result(), right.result()
    else:
        packet, actual = data(dict(alert), source), pipeline(dict(alert), output)

    # Pipeline compares both multisets before requesting the mismatched keys.
    def group(signatures):
        grouped = defaultdict(list)
        for *key, digest in signatures:
            grouped[tuple(key)].append(digest)
        return grouped

    staged, observed = group(packet["signatures"]), group(actual)
    selected = sorted(
        k for k in staged.keys() | observed.keys() if staged.get(k) != observed.get(k)
    )
    expected = source("rows", selected) if selected else []
    output_rows = output("rows", selected) if selected else []
    impact, changes = join(dict(alert), expected, output_rows)
    residual = alert["delta_cents"] - impact - (packet["source"] or 0)
    return {
        "decision": choice.route,
        "tools": log,
        "requested_keys": selected,
        "control": packet["control"],
        "handoff_rows": len(expected) if choice.route == "team" else 0,
        "answer": [packet["source"], impact, residual, changes],
    }


if __name__ == "__main__":
    materialize(FOLDER, SCENARIOS, DAYS)
    results = {uid: explore(uid) for uid in SCENARIOS}
    labels = json.loads((HERE / "discovery.labels.json").read_bytes())
    for uid, r in results.items():
        print(uid, r["answer"] == labels[uid], r["control"])
    (FOLDER.parent / "discovery-check.json").write_text(json.dumps(results, indent=2))
    if {uid: r["answer"] for uid, r in results.items()} != labels:
        raise SystemExit(1)
