"""Hybrid service workflow. Replay pure tool reads, never resend an uncertain provider request."""

import asyncio
import json
import os
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict

import httpx
from fastapi.encoders import jsonable_encoder
from langgraph.graph import END, START, StateGraph

from artifacts import lock_entries
from cost_ledger import campaign_name, reserve_cost, settle_cost
from hybrid import diagnose, format_key
from investigation import route_investigation
from provider_profile import (
    INPUT,
    MAX_CALLS,
    MODEL,
    OUTPUT,
    PRICING_VERSION,
    REASONING_EFFORT,
    RUN_LIMIT,
    SLOT_RESERVATION,
    build_request,
)
from quality.model_eval import API
from quality.pilot import key
from remediation import HERE, prepare, stage
from run_insights import insights
from service_store import LostLease, encode, fingerprint

LIMIT = RUN_LIMIT
KEY_MAPPING_VERSION = 2


class UncertainCharge(RuntimeError):
    pass


class Waiting(RuntimeError):
    pass


class State(TypedDict, total=False):
    binding: str
    completed: dict
    diagnosis: dict


def bundle(job, root):
    from service_worker import catalog

    if job["incident"] not in catalog():
        raise ValueError("Project changed")
    preset = job["incident"]["preset"]
    project, _ = stage(preset, root)
    spec, evidence, _ = prepare(preset, root, project)
    case = root / "case"
    if preset == "shop":
        original = HERE.parent / "demo/case_004"
        for path in (
            "case.json",
            "snapshot.duckdb",
            "artifacts/manifest.json",
            "artifacts/run_results.json",
        ):
            (case / path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(original / path, case / path)
        for version in ("before", "after"):
            dest = case / "sql" / version
            dest.mkdir(parents=True)
            shutil.copyfile(
                root / (version + ".sql"), dest / "int_orders_with_store.sql"
            )
    shutil.copyfile(
        root / ("shop.json" if preset == "shop" else "project.json"), case / "spec.json"
    )
    shutil.copyfile(
        project / "models" / (spec.metric_relation.split(".")[1] + ".sql"),
        case / "metric.sql",
    )
    inputs = lock_entries(case, case / "spec.json", case / "metric.sql")
    if inputs != evidence["input_sha256"]:
        raise ValueError("Bundle drift")
    (case / "lock.json").write_text(
        encode(
            {
                "schema_version": 1,
                "publication_mode": "historical_published",
                "inputs": inputs,
            }
        )
    )
    evidence["sql"] = {
        v: (root / (v + ".sql")).read_text() for v in ("before", "after")
    }
    evidence["insights"] = insights(case / "snapshot.duckdb",spec,evidence)
    return (
        case,
        spec,
        json.loads((case / "case.json").read_bytes())["alert"],
    ), jsonable_encoder(evidence)


def compact(messages):
    """Large contracts use opaque groups with identical multiplicity and field-change patterns."""
    messages = json.loads(encode(messages))
    views = {}
    for m in messages:
        if m["role"] == "tool":
            payload = json.loads(m["content"])
            if payload["tool"] in (
                "request_staged_rows",
                "staged_rows",
                "published_rows",
            ):
                views[payload["tool"]] = payload["rows"]
    if not any(len(rows) > 32 for rows in views.values()):
        return messages, {}
    groups = defaultdict(list)
    if "published_rows" in views and len(views) > 1:

        def index(rows):
            result = defaultdict(Counter)
            for *k, day, value in rows:
                result[format_key(k)][day, value] += 1
            return result

        def projection(counts, field):
            projected = Counter()
            for row, count in counts.items():
                projected[row[field]] += count
            return projected

        before = index(views.get("request_staged_rows", views.get("staged_rows", [])))
        after = index(views["published_rows"])
        for k in sorted(before.keys() | after.keys()):
            a, b = before[k], after[k]
            if a != b:
                groups[
                    (
                        a.total(),
                        b.total(),
                        bool(a and b and projection(a, 0) != projection(b, 0)),
                        bool(a and b and projection(a, 1) != projection(b, 1)),
                    )
                ].append(k)
    mapping = {f"group{i}": keys for i, keys in enumerate(groups.values())}
    for m in messages:
        if m["role"] == "tool":
            payload = json.loads(m["content"])
            if payload["tool"] in views:
                m["content"] = encode(
                    {"tool": payload["tool"], "row_count": len(payload["rows"])}
                )
    if mapping:
        messages.append(
            {
                "role": "user",
                "content": "Submit one change per group using group ID as key. Values are staged count per key, published count per key, date changed, amount changed. "
                + encode(dict(zip(mapping, groups, strict=True))),
            }
        )
    return messages, mapping


def provider(role, messages, options, deadline):
    with httpx.Client(
        headers={"Authorization": "Bearer " + key()}, trust_env=False
    ) as client:
        api = API(client, MODEL)
        calls = api(role, messages, options, deadline)
        return calls, api.receipts[0]


def dispatch(store, rid, token, slot, request, *, read_only=False):
    role, messages, options, deadline, binding = request
    signature = fingerprint([MODEL, binding, role, messages, options])
    reservation = f"run/{rid}/{slot}"
    with store.transaction():
        store.owned(rid, token)
        row = store.sql(
            "SELECT request_hash,response,receipt FROM dii_provider_calls WHERE run_id=? AND slot=?",
            rid,
            slot,
        ).fetchone()
        if row:
            if row[0] != signature:
                raise ValueError("Request drift")
            if row[1] is None:
                raise UncertainCharge("Provider outcome unknown")
            return json.loads(row[1]), json.loads(row[2])
        if read_only:
            raise ValueError("Missing receipt")
        build_request(MODEL, messages, options)
        total, count = store.sql(
            "SELECT COALESCE(SUM(reserved),0),count(*) FROM dii_provider_calls WHERE run_id=?",
            rid,
        ).fetchone()
        if (
            total + SLOT_RESERVATION > LIMIT
            or count >= MAX_CALLS
            or time.monotonic() >= deadline
        ):
            raise ValueError("Run limit")
        item = store.load(rid, True)
        campaign = item["options"].get("cost_campaign") or campaign_name("interactive")
        item["options"]["cost_campaign"] = campaign
        reserve_cost(
            store,
            reservation,
            item["incident"]["project_id"],
            campaign,
            SLOT_RESERVATION,
        )
        if time.monotonic() >= deadline:
            raise ValueError("Run limit")
        store.owned(rid, token)
        store.sql(
            "INSERT INTO dii_provider_calls(run_id,slot,request_hash,reserved) VALUES (?,?,?,?)",
            rid,
            slot,
            signature,
            SLOT_RESERVATION,
        )
        store.event(item, "llm_reserved", role=role, slot=slot, model=MODEL)
    try:
        calls, usage = provider(role, messages, options, deadline)
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc) in {
            "rate_limited",
            "unpriced_response",
            "invalid_usage",
        }:
            store.advance(
                rid, token, "llm_unconfirmed", role=role, slot=slot, reason=str(exc)
            )
        raise UncertainCharge("No confirmed receipt") from exc
    with store.transaction():
        try:
            store.owned(rid, token)
        except LostLease:
            owns_run = False
        else:
            owns_run = True
        settle_cost(store, reservation, usage["cost"])
        recorded = store.sql(
            "UPDATE dii_provider_calls SET response=?,receipt=? WHERE run_id=? AND slot=? AND response IS NULL",
            encode(calls),
            encode(usage),
            rid,
            slot,
        ).rowcount
        # A late receipt still settles billing. Only the lease holder publishes
        # an event, in the same commit as the receipt.
        if recorded and owns_run:
            store.event(
                store.load(rid, True), "llm_completed", role=role, slot=slot,
                cost_micro_usd=usage["cost"], input_tokens=usage["input"],
                output_tokens=usage["output"], cached_tokens=usage.get("cached", 0),
            )
    return calls, usage


def expand(calls, mapping):
    if mapping and calls:
        for call in calls:
            fn = call["function"]
            if fn["name"] == "submit":
                args = json.loads(fn["arguments"])
                args["changes"] = [
                    {"key": k, "reason": c["reason"]}
                    for c in args["changes"]
                    for k in mapping[c["key"]]
                ]
                fn["arguments"] = encode(args)
    return calls


def workflow(saver, store, job, token, item, evidence):
    rid = job["id"]
    choice = route_investigation(
        {"requires_discovery": True}, job["options"]["route"], team_enabled=True
    )
    binding = fingerprint(
        [
            rid,
            job["incident"],
            choice.route,
            MODEL,
            [PRICING_VERSION, REASONING_EFFORT, INPUT, OUTPUT],
            KEY_MAPPING_VERSION,
            evidence["logical_snapshot_sha256"],
            item[2],
        ]
    )

    deadline_limit = time.monotonic() + 90

    def step(state):
        if state["binding"] != binding:
            raise ValueError("Checkpoint mismatch")
        completed = state["completed"].copy()
        pending = {}
        # A previous round is durable when LangGraph starts the next step.
        if completed:
            store.advance(
                rid, token, "checkpoint_saved", role="system", calls=len(completed)
            )

        def invoke(role, messages, options, deadline):
            index = sum(m["role"] == "assistant" for m in messages)
            slot = f"{role}-{index}"
            packed, mapping = compact(messages)
            request = role, packed, options, min(deadline, deadline_limit), binding
            if slot not in completed:
                # Only expose evidence names and row counts, never tool payloads.
                for message in reversed(messages):
                    if message["role"] != "tool":
                        break
                    data = json.loads(message["content"])
                    handoff = data["tool"] == "request_staged_rows"
                    store.advance(
                        rid,
                        token,
                        "evidence_handoff" if handoff else "tool_read",
                        role=role,
                        slot=slot,
                        tool=data["tool"],
                        rows=len(data["rows"]),
                    )
                pending[slot] = request
                raise Waiting
            calls, usage = dispatch(store, rid, token, slot, request, read_only=True)
            if completed[slot] != fingerprint([calls, usage]):
                raise ValueError("Receipt drift")
            return expand(calls, mapping)

        try:
            diagnosis = diagnose(item, invoke, choice.route)
        except Waiting:
            with ThreadPoolExecutor(2) as pool:
                tasks = {
                    slot: pool.submit(dispatch, store, rid, token, slot, req)
                    for slot, req in pending.items()
                }
                for slot, future in tasks.items():
                    completed[slot] = fingerprint(list(future.result()))
            return {"completed": completed}
        return {"diagnosis": diagnosis}

    graph = StateGraph(State)
    graph.add_node("round", step)
    graph.add_edge(START, "round")
    graph.add_conditional_edges(
        "round", lambda state: END if "diagnosis" in state else "round"
    )
    return graph.compile(checkpointer=saver), binding, choice


async def run_hybrid(store, saver, job, token):
    if os.getenv("DII_ENABLE_HYBRID") != "1":
        raise ValueError("Hybrid disabled")
    rid = job["id"]
    with tempfile.TemporaryDirectory(prefix="dii_live_") as folder:
        item, evidence = await asyncio.to_thread(bundle, job, Path(folder))
        graph, binding, choice = workflow(saver, store, job, token, item, evidence)
        config = {"configurable": {"thread_id": rid}}
        saved = await graph.aget_state(config)
        if saved.values and saved.values.get("binding") != binding:
            raise ValueError("Run context changed")
        await asyncio.to_thread(
            store.advance,
            rid,
            token,
            "routed",
            role="router",
            route=choice.route,
            model=MODEL,
        )
        if saved.values:
            await asyncio.to_thread(
                store.advance,
                rid,
                token,
                "checkpoint_restored",
                role="system",
                calls=len(saved.values.get("completed", {})),
                attempt=job["attempt"],
            )
        state = saved.values
        if not state or saved.next:
            state = await graph.ainvoke(
                None if state else {"binding": binding, "completed": {}},
                config,
                durability="sync",
            )
        else:
            # Final checkpoint may precede the queue commit. Rebuild the diagnosis
            # from recorded calls only, including fresh independent SQL verification.
            def replay(role, messages, options, deadline):
                slot = f"{role}-{sum(m['role'] == 'assistant' for m in messages)}"
                packed, mapping = compact(messages)
                if slot not in state["completed"]:
                    raise ValueError("Incomplete checkpoint")
                request = role, packed, options, deadline, binding
                calls, usage = dispatch(
                    store, rid, token, slot, request, read_only=True
                )
                if state["completed"][slot] != fingerprint([calls, usage]):
                    raise ValueError("Receipt drift")
                return expand(calls, mapping)

            refreshed = await asyncio.to_thread(diagnose, item, replay, choice.route)
            for field in ("verified", "verdict", "changes", "calculation", "trace"):
                if refreshed.get(field) != state["diagnosis"].get(field):
                    raise ValueError("Final checkpoint drift")
            state["diagnosis"] = refreshed
        diagnosis = state["diagnosis"]
        diagnosis["run_id"] = rid
    with store.transaction(False):
        calls = [
            dict(slot=k, **json.loads(v))
            for k, v in store.sql(
                "SELECT slot,receipt FROM dii_provider_calls WHERE run_id=? ORDER BY slot",
                rid,
            )
        ]
    ok = diagnosis["verified"]
    trace = diagnosis["trace"]
    effects = evidence["effects"] if ok else []
    report = {
        "run_id": rid,
        "case_id": evidence["case_id"],
        "mode": "hybrid",
        "model": MODEL,
        "snapshot_sha256": evidence["input_sha256"]["snapshot"],
        "decision": jsonable_encoder(choice),
        "verdict": diagnosis["verdict"],
        "accepted_effects": effects,
        "unresolved": [] if ok else list(choice.unresolved),
        "residual_cents": evidence["observed_delta_cents"]
        - sum(e["cents"] for e in effects),
        "conflicts": [],
        "findings": diagnosis.get("changes", []),
        "calls": calls,
        "hybrid": diagnosis,
        "rechecks": 0,
        "recheck_trigger": None,
        "handoffs": [e for events in trace.values() for e in events if "from" in e],
        "budget": {
            "settled_micro_usd": sum(c["cost"] for c in calls),
            "limit_micro_usd": LIMIT,
        },
    }
    await asyncio.to_thread(
        store.advance,
        rid,
        token,
        "verified" if ok else "abstained_evidence",
        verdict=diagnosis["verdict"],
        role="verifier",
    )
    return report, evidence
