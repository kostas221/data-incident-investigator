"""Hybrid diagnosis of historical alerts with a reviewed, grain-preserving baseline."""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import uuid4

from artifacts import lock_entries
from contract_attribution import analyze
from contracts import ContractError, ProjectSpec
from quality.agents import solve


@dataclass(frozen=True)
class Calculation:
    source_cents: int | None
    impact_cents: int
    residual_cents: int
    control_status: str


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def totals(rows, width):
    result = defaultdict(lambda: [0, 0])
    for row in rows:
        require(
            len(row) == width + 2
            and type(row[-1]) is int
            and isinstance(row[-2], str)
            and bool(row[-2]),
            "bad_row",
        )
        require(None not in row[:-2], "null_business_key")
        require(
            all(type(part) in (str, int) for part in row[:-2]),
            "unsupported_business_key",
        )
        result[row[-2]][0] += row[-1]
        result[row[-2]][1] += 1
    return [[day, *result[day]] for day in sorted(result)]


def calculate(alert, width, staged, published, daily, control):
    """No LLM values or oracle labels enter the calculation."""
    before, after = totals(staged, width), totals(published, width)
    periods = [alert["baseline_period"], alert["current_period"]]
    require(
        all([r[0] for r in rows] == periods for rows in (before, after)),
        "missing_period",
    )
    require(
        all(
            len(r) == 3 and type(r[1]) is int and type(r[2]) is int
            for r in daily + control
        ),
        "bad_total",
    )
    require(before == daily, "staging_mismatch")
    require(len({tuple(r[:-2]) for r in staged}) == len(staged), "ambiguous_grain")
    require(
        all(
            type(alert[k]) is int
            for k in ("observed_cents", "baseline_cents", "delta_cents")
        ),
        "invalid_cents",
    )
    require(
        alert["baseline_cents"] == before[0][1]
        and alert["observed_cents"] == after[1][1]
        and alert["delta_cents"] == after[1][1] - before[0][1],
        "alert_mismatch",
    )
    status = "verified" if control == before else "mismatch" if control else "missing"
    source = before[1][1] - before[0][1] if status == "verified" else None
    impact = after[1][1] - before[1][1]
    return Calculation(
        source, impact, alert["delta_cents"] - impact - (source or 0), status
    )


def evidence(audit):
    team = set(audit) == {"data", "pipeline"}
    require(team or set(audit) == {"single"}, "invalid_roles")
    refs = {}
    for role, events in audit.items():
        required = set()
        if role != "pipeline":
            required.update(("staged_daily", "control"))
        if role != "data":
            required.update(
                ("published_rows", "request_staged_rows" if team else "staged_rows")
            )
        final = events[-1]
        require(
            final["tool"] == "submit" and required <= set(final["citations"]),
            "missing_citation",
        )
        reads = {e["tool"]: e for e in events[:-1]}
        require(
            set(final["citations"]) <= reads.keys() and len(reads) == len(events) - 1,
            "unseen_reference",
        )
        for name in required:
            event = reads[name]
            require(event["turn"] < final["turn"], "same_turn")
            if name == "request_staged_rows":
                require(event.get("from") == "data", "invalid_handoff")
                name = "staged_rows"
            refs[name] = event["rows"]
    return refs


REASONS = {
    "missing_key": "missing",
    "amount_mismatch": "amount",
    "fanout": "fanout",
    "business_date_shifted_or_null": "date",
}


def format_key(parts):
    """Preserve readable '/' keys for simple strings and use canonical JSON otherwise."""
    if (
        parts
        and all(
            isinstance(k, str) and k and "/" not in k and not k.startswith("[")
            for k in parts
        )
    ):
        return "/".join(parts)
    return json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False)


def verify(folder, lock, calculation, decision, refs):
    """Independent historical SQL replay from a checked copy, without grading labels."""
    result = analyze(folder, folder / "spec.json", folder / "metric.sql", lock)
    require(
        result["verdict"] != "abstained"
        and not result.get("previous_version_row_diff"),
        "invalid_replay",
    )
    matrix = result["matrix_cents"]
    impact = matrix["new_on_current_cents"] - matrix["old_on_current_cents"]
    control = result["source_control_cents"]
    source = control[1] - control[0] if control else None
    status = (
        "verified"
        if control
        else "missing"
        if "source_control_unavailable" in result["issues"]
        else "mismatch"
    )
    require(
        calculation == Calculation(source, impact, result["residual_cents"], status),
        "calculation_mismatch",
    )
    require(decision["control_status"] == status, "unsupported_control")
    expected = {}
    for row in result["row_diff"]:
        require(
            row["reason"] in REASONS
            and isinstance(row["key"], (list, tuple))
            and bool(row["key"])
            and all(not isinstance(k, (dict, list, tuple)) for k in row["key"]),
            "unsupported_grain",
        )
        expected[format_key(row["key"])] = REASONS[row["reason"]]
    claims = decision["changes"]
    require(
        isinstance(claims, list) and all(set(c) == {"key", "reason"} for c in claims),
        "invalid_claim",
    )
    require(
        len(claims) == len(expected)
        and {c["key"]: c["reason"] for c in claims} == expected,
        "unsupported_change",
    )
    # Bind every cited projection to the original snapshot, including totals-preserving substitutions.
    import duckdb

    spec = ProjectSpec.load((folder / "spec.json").read_bytes())
    columns = ", ".join((*spec.business_key, spec.period_column, spec.amount_column))
    with duckdb.connect(
        str(folder / "snapshot.duckdb"),
        read_only=True,
        config={"enable_external_access": False},
    ) as db:
        for name, table in (
            ("staged_rows", spec.expected_relation),
            ("published_rows", spec.observed_relation),
        ):
            rows = db.execute(f"select {columns} from {table} order by all").fetchall()
            require(
                json.loads(json.dumps(rows, default=str)) == refs[name],
                "changed_projection",
            )
        cols = f"{spec.period_column}, {spec.metric_amount_column}, {spec.source_count_column}"
        ledger = db.execute(
            f"select {cols} from {spec.source_relation} order by 1"
        ).fetchall()
        require(
            json.loads(json.dumps(ledger, default=str)) == refs["control"],
            "changed_control",
        )
    return result["verdict"], result["issues"]


def diagnose(item, invoke, route="team"):
    folder, spec, alert = item
    lock = json.loads((folder / "lock.json").read_bytes())
    require(
        lock["publication_mode"] == "historical_published", "unsupported_publication"
    )
    require(
        lock_entries(folder, folder / "spec.json", folder / "metric.sql")
        == lock["inputs"],
        "changed_inputs",
    )
    require(
        spec == ProjectSpec.load((folder / "spec.json").read_bytes())
        and alert == json.loads((folder / "case.json").read_bytes())["alert"],
        "changed_context",
    )
    run = {
        "schema_version": 2,
        "case": json.loads((folder / "case.json").read_bytes())["case_id"],
        "run_id": uuid4().hex,
        "snapshot": lock["inputs"]["snapshot"],
        "route": route,
        "verified": False,
        "verdict": "abstained",
    }
    decision, audit, error = solve(item, route, invoke, grounded=True)
    for events in audit.values():
        for event in events:
            if "rows" in event:
                event["sha256"] = sha256(
                    json.dumps(event["rows"], separators=(",", ":")).encode()
                ).hexdigest()
    run["trace"] = {
        role: [{k: v for k, v in e.items() if k != "rows"} for e in events]
        for role, events in audit.items()
    }
    if error or not decision:
        reason = (
            error
            if error in {"row_limit", "null_business_key", "unsupported_business_key"}
            else "agent_submission_failed"
        )
        return run | {"reason": reason}
    try:
        refs = evidence(audit)
        amounts = calculate(
            alert,
            len(spec.business_key),
            refs["staged_rows"],
            refs["published_rows"],
            refs["staged_daily"],
            refs["control"],
        )
        verdict, issues = verify(folder, lock, amounts, decision, refs)
    except (ValueError, TypeError, KeyError, IndexError, ContractError) as exc:
        return run | {
            "reason": str(exc)
            if type(exc) == ValueError and str(exc).isidentifier()
            else "verification_failed"
        }
    return run | {
        "verified": True,
        "verdict": verdict,
        "issues": issues,
        "calculation": asdict(amounts),
        "changes": decision["changes"],
    }
