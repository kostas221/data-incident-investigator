"""Persist only JSON workflow boundaries. No provider, connection or ledger enters a checkpoint."""
import os

os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"

import asyncio
import json
import logging
import re
import tempfile
from collections import Counter
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TypedDict

import aiosqlite
from fastapi.encoders import jsonable_encoder
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from psycopg import OperationalError
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from dii_v1_1_kit.otel_genai import export_run_trace_if_configured
from investigation import Investigation, offline_provider, route_investigation
from remediation import HERE, prepare, remediate, stage
from run_insights import insights
from service_store import LEASE, LostLease, Store, fingerprint

LOG = logging.getLogger("dii.worker")


def catalog():
    projects = []
    for preset, path, case in (
        ("shop", HERE / "projects/shop.json", HERE.parent / "demo/case_004/case.json"),
        ("invoices-b01", HERE / "projects/invoices/project.json", HERE / "projects/invoices/fixtures/B01.json"),
    ):
        spec, fixture = [json.loads(p.read_bytes()) for p in (path, case)]
        alert = fixture.get("alert", fixture)
        manifest = json.loads((HERE / "projects/remediation.lock.json").read_bytes())[preset]
        projects.append(dict(preset=preset, project_id=spec["project_id"], case_id=fixture["case_id"],
                             project_version=fingerprint(manifest), metric=spec["metric"], currency=spec["currency"],
                             observed_at=fixture["observed_at"], publication_mode="historical_published",
                             **{k: alert[k] for k in ("baseline_period", "current_period", "baseline_cents", "observed_cents")}))
    return projects


def analyze_incident(incident):
    if incident not in catalog():
        raise ValueError("Project version changed")
    with tempfile.TemporaryDirectory(prefix="dii_job_") as folder:
        root = Path(folder)
        preset = incident["preset"]
        project, _ = stage(preset, root)
        spec, evidence, snapshot = prepare(preset, root, project)
        evidence["sql"] = {name: (root / f"{name}.sql").read_text(encoding="utf-8")
                           for name in ("before", "after")}
        evidence["insights"] = insights(snapshot,spec,evidence)
        return jsonable_encoder(evidence)


class State(TypedDict, total=False):
    run_id: str
    evidence: dict
    report: dict


def verify_report(report, evidence, rid):
    """Revalidate checkpoint and replay outputs against the original deterministic analysis."""
    if (report["run_id"] != rid or report["case_id"] != evidence["case_id"]
            or report["snapshot_sha256"] != evidence["input_sha256"]["snapshot"]):
        raise ValueError("Run or snapshot mismatch")
    accepted = report["accepted_effects"]
    if (any(type(e["cents"]) is not int or e not in evidence["effects"] for e in accepted)
            or len({e["kind"] for e in accepted}) != len(accepted)
            or type(report["residual_cents"]) is not int
            or sum(e["cents"] for e in accepted) + report["residual_cents"] != evidence["observed_delta_cents"]):
        raise ValueError("Unsupported or unreconciled effects")
    complete = report["verdict"] == "complete"
    if complete and (evidence["verdict"] != "complete" or report["residual_cents"]
                     or report["unresolved"] or report["conflicts"] or accepted != evidence["effects"]):
        raise ValueError("Incomplete evidence cannot produce a complete report")
    return dict(report, observed_delta_cents=evidence["observed_delta_cents"],
                logical_snapshot_sha256=evidence.get("logical_snapshot_sha256"),
                affected_keys_count=evidence.get("affected_keys_count", 0),
                row_reasons=dict(Counter(row["reason"] for row in evidence.get("row_diff", []))),
                attribution=evidence.get("attribution") if complete else None)


def verified_parent(parent, job):
    if (parent["id"] != job["parent_run_id"] or parent["incident_id"] != job["incident_id"]
            or parent["incident"] != job["incident"] or parent["state"] != parent["report"]["verdict"]
            or fingerprint(parent["report"]) != parent["report_hash"]
            or fingerprint(parent["evidence"]) != parent["evidence_hash"]):
        raise ValueError("Parent run changed")
    verify_report(parent["report"], parent["evidence"], parent["id"])


def workflow(saver, store, job, token):
    rid = job["id"]

    def emit(kind, **payload):
        store.advance(rid, token, kind, **payload)

    def collect(state):
        emit("collecting", role="verifier")
        return {"evidence": analyze_incident(job["incident"])}

    def investigate(state):
        evidence = state["evidence"]
        choice = route_investigation(evidence, job["options"]["route"], team_enabled=True)
        emit("routed", role="router", route=choice.route, reason=choice.reason)

        def simulate(request):
            if request.assignment.role == job["options"].get("timeout_worker"):
                raise TimeoutError("Simulated worker timeout")
            return offline_provider(request)

        run = Investigation(evidence, choice, simulate, timeout_s=10, max_tokens=4096,
                            run_id=rid, emit=emit)
        result = jsonable_encoder(run.run())
        return {"report": result}

    def verify(state):
        report = verify_report(state["report"], state["evidence"], rid)
        emit("verified", role="verifier", verdict=report["verdict"])
        return {"report": report}

    graph = StateGraph(State)
    for name, node in (("collect", collect), ("investigate", investigate), ("verify", verify)):
        graph.add_node(name, node)
    graph.add_edge(START, "collect")
    graph.add_edge("collect", "investigate")
    graph.add_edge("investigate", "verify")
    graph.add_edge("verify", END)
    return graph.compile(checkpointer=saver)


async def execute(store, saver, job, token):
    rid = job["id"]

    async def advance(kind, **data):
        await asyncio.to_thread(store.advance, rid, token, kind, **data)

    if job["kind"] in {"proposal", "replay"}:
        parent = await asyncio.to_thread(store.read, job["parent_run_id"])
        verified_parent(parent, job)
    if job["kind"] == "proposal":
        if parent["state"] != "complete":
            await advance("rejected", error="incomplete_report")
            return
        await advance("validating", role="remediation")
        def progress(kind, **payload):
            store.advance(rid, token, kind, role="remediation", **payload)

        proposal = await asyncio.to_thread(remediate, job["incident"]["preset"], parent=parent, emit=progress)
        verified_parent(await asyncio.to_thread(store.read, job["parent_run_id"]), job)
        if (proposal["validation_state"] != "awaiting_human_review"
                or proposal["run_id"] != parent["id"]
                or proposal["project_hash"] != job["incident"]["project_version"]
                or proposal["case_id"] != parent["report"]["case_id"]
                or proposal["logical_snapshot_sha256"] != parent["evidence"].get("logical_snapshot_sha256")
                or any(proposal["evidence_refs"][k] != parent["evidence"]["input_sha256"][k]
                       for k in ("project", "before_sql", "after_sql", "metric_sql"))
                or jsonable_encoder(proposal["row_diff"]) != parent["evidence"]["row_diff"]
                or proposal["predicted_change_cents"] != -sum(e["cents"] for e in parent["report"]["accepted_effects"]
                                                              if e["kind"] == "pipeline_version_effect")):
            await advance("rejected", error="evidence_mismatch")
            return
        await advance("ready_for_review", proposal=proposal, source_report_hash=parent["report_hash"])
        return
    if job["kind"] == "run" and job["options"].get("mode") == "hybrid":
        from hybrid_worker import run_hybrid
        report, evidence = await run_hybrid(store, saver, job, token)
    elif job["kind"] == "replay":
        await advance("replayed", source_report_hash=parent["report_hash"])
        # A replay links to the original trace. It emits no new provider calls or charges.
        original = parent["report"]
        report = dict(original, run_id=rid, mode="replay", source_run_id=original.get("source_run_id", parent["id"]),
                      budget={name: 0 for name in original["budget"]}, calls=[], findings=[], handoffs=[],
                      rechecks=0, recheck_trigger=None)
        evidence = parent["evidence"]
    else:
        graph = workflow(saver, store, job, token)
        config = {"configurable": {"thread_id": rid}}
        saved = await graph.aget_state(config)
        if saved.values and not saved.next:
            state = saved.values
        else:
            state = await graph.ainvoke(None if saved.values else {"run_id": rid}, config, durability="sync")
        report, evidence = state["report"], state["evidence"]
    report = verify_report(report, evidence, rid)
    await advance(report["verdict"], report=report, evidence=evidence, report_hash=fingerprint(report),
                  evidence_hash=fingerprint(evidence))


_SECRET_PATTERN = re.compile(r"(?i)(?:sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{16,}|bearer\s+[a-z0-9._-]{12,})")


def _redact_error(exc: BaseException) -> str:
    return _SECRET_PATTERN.sub("[REDACTED]", str(exc))[:500]


async def prune_checkpoint(store, saver, rid):
    """Explicit retention operation. Never remove a resumable thread."""
    item = await asyncio.to_thread(store.read, rid)
    if item["state"] not in {"complete", "partial", "abstained", "cancelled", "failed"}:
        return False
    await saver.adelete_thread(rid)
    return True


def _export_trace_safely(store, rid):
    if not os.getenv("DII_TRACE_DIR") and not os.getenv("DII_OTLP_ENDPOINT"):
        return
    try:
        item = store.read(rid)
        events, _ = store.events(rid, 0)
        export_run_trace_if_configured(item, events)
    except Exception as exc:  # noqa: BLE001 - telemetry must never fail a verified run
        LOG.warning("Trace export skipped for %s (%s)", rid, type(exc).__name__)


async def work_once(store, saver):
    claimed = await asyncio.to_thread(store.claim)
    if not claimed:
        return False
    job, token = claimed
    rid = job["id"]
    task = asyncio.create_task(execute(store, saver, job, token))
    try:
        while not task.done():
            done, _ = await asyncio.wait([task], timeout=LEASE / 3)
            if not done:
                await asyncio.to_thread(store.beat, rid, token)
        await task
    except LostLease:
        pass
    except (OperationalError, PoolTimeout):
        if not store.pg:
            raise
        # Release by lease expiry. Durable provider slots prevent duplicate sends.
        raise
    except Exception as exc:  # noqa: BLE001 - record job failure without leaking provider or dbt payloads
        LOG.error("Job %s stopped (%s: %s)", rid, type(exc).__name__, _redact_error(exc))
        with suppress(LostLease):
            await asyncio.to_thread(store.advance, rid, token, "failed", error=type(exc).__name__)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(_export_trace_safely, store, rid)
    return True


async def worker(store, saver):
    while True:
        try:
            if not await work_once(store, saver):
                await asyncio.sleep(.2)
        except (OperationalError, PoolTimeout):
            if not store.pg:
                raise
            LOG.warning("PostgreSQL unavailable, retrying worker after backoff")
            await asyncio.sleep(2)


@asynccontextmanager
async def backend(location, postgres):
    store = await asyncio.to_thread(Store, location, postgres)
    serde = JsonPlusSerializer(allowed_msgpack_modules=(), pickle_fallback=False)
    try:
        if postgres:
            async with AsyncPostgresSaver.from_conn_string(location, serde=serde) as saver:
                # The saver runs concurrent index migrations outside a transaction.
                await saver.conn.execute("SELECT pg_advisory_lock(917306)")
                try:
                    await saver.setup()
                finally:
                    await saver.conn.execute("SELECT pg_advisory_unlock(917306)")
            async with AsyncConnectionPool(
                location, min_size=1, max_size=4, open=False,
                check=AsyncConnectionPool.check_connection,
                kwargs={"autocommit":True,"prepare_threshold":0,"row_factory":dict_row},
            ) as pool:
                yield store, AsyncPostgresSaver(pool, serde=serde)
        else:
            async with aiosqlite.connect(str(location) + ".checkpoints") as db:
                saver = AsyncSqliteSaver(db, serde=serde)
                await saver.setup()
                yield store, saver
    finally:
        await asyncio.to_thread(store.close)
