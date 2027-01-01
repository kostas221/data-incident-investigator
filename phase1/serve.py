"""Local-only DII API. Launch with uv run phase1/serve.py --local."""
import argparse
import asyncio
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from bundle_registry import list_registry_entries
from dii_v1_1_kit import odcs_to_yaml
from git_export import build_export, verify
from publication import DraftRequest, destination, enqueue
from review import Decision, checked, decide
from service_store import TERMINAL, Conflict, Missing, encode, fingerprint
from service_worker import backend, catalog, worker


class Incident(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: Literal["shop", "invoices-b01"]
    project_version: str | None = None


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["offline", "hybrid"] = "offline"
    route: Literal["auto", "rules", "single", "team"] = "auto"
    budget_profile: Literal["demo"] = "demo"
    timeout_worker: Literal["pipeline", "data"] | None = None


Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9._:-]{1,128}$")]


def create_app(location, postgres=False, workers=1):
    @asynccontextmanager
    async def lifespan(app):
        async with backend(location, postgres) as (store, saver):
            await asyncio.to_thread(store.prune_requests)
            app.state.store = store
            tasks = [asyncio.create_task(worker(store, saver)) for _ in range(workers)]
            app.state.workers = tasks
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="Data Incident Investigator", version="1.1", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.middleware("http")
    async def reject_cross_origin_mutations(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin is not None:
                parsed = urlparse(origin)
                if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "testserver"}:
                    return JSONResponse({"detail": "Cross-origin mutation rejected"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(Missing)
    async def missing(request, exc):
        return JSONResponse({"detail": "Unknown resource"}, status_code=404)

    def store():
        return app.state.store

    def change(key, path, body, action):
        return store().request(key, fingerprint([path, body]), action)

    @app.get("/health")
    def health():
        if any(t.done() for t in app.state.workers):
            raise HTTPException(503, "Worker stopped")
        return {"backend": "postgresql" if postgres else "sqlite", "workers": workers, "mode": "offline", "hybrid_enabled": os.getenv("DII_ENABLE_HYBRID") == "1"}

    @app.get("/v1/projects")
    def projects():
        return catalog()

    @app.get("/v1/registry")
    def registry():
        return list_registry_entries()

    @app.post("/v1/incidents", status_code=201)
    def create(body: Incident, key: Key):
        def save():
            project = next(p for p in catalog() if p["preset"] == body.preset)
            if body.project_version is not None and body.project_version != project["project_version"]:
                raise Conflict("Project version changed")
            return store().incident(project)
        return change(key, "incidents", body.model_dump(), save)

    @app.post("/v1/incidents/{iid}/runs", status_code=202)
    def start(iid: str, body: Options, key: Key):
        if body.timeout_worker and body.route != "team":
            raise HTTPException(422, "Timeout simulations require team routing")
        if body.mode == "hybrid":
            if os.getenv("DII_ENABLE_HYBRID") != "1":
                raise HTTPException(403, "Hybrid runs disabled on this server")
            if body.timeout_worker or body.route == "rules":
                raise HTTPException(422, "Hybrid requires auto, single or team without simulated failures")
        data = body.model_dump(exclude_none=True)
        return change(key, ["runs", iid], data, lambda: store().enqueue(iid, data))

    def public(item):
        actions = []
        if item["state"] not in TERMINAL:
            actions.append("cancel")
        if "report" in item:
            actions.append("replay")
            if eligible(item):
                actions.append("proposals")
        return dict({k: v for k, v in item.items() if k != "evidence"}, allowed_actions=actions)

    def eligible(item):
        if item.get("evidence", {}).get("insights", {}).get("join", {}).get("status") == "unknown":
            return False
        if item["options"].get("mode") == "hybrid":
            from remediation import verified_hybrid
            if not verified_hybrid(item["report"], item["evidence"]):
                return False
        return item["state"] == "complete" and any(
            e["kind"] == "pipeline_version_effect" and e["cents"] for e in item["report"]["accepted_effects"])

    @app.get("/v1/runs")
    def history(limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
        return store().history(limit, offset)

    @app.get("/v1/runs/{rid}")
    def status(rid: str):
        item = store().read(rid)
        return get_proposal(rid) if item["kind"] == "proposal" else public(item)

    def insights_for(rid):
        item = store().read(rid)
        data = item.get("evidence", {})
        if "insights" not in data:
            raise HTTPException(404, "No insights recorded for this run")
        if fingerprint(data) != item.get("evidence_hash"):
            raise Conflict("Evidence changed")
        return data["insights"]

    @app.get("/v1/runs/{rid}/insights")
    def insights(rid: str):
        data = insights_for(rid)
        return {k: data[k] for k in ("summary", "join")} | {"exports": list(data["exports"])}

    @app.get("/v1/runs/{rid}/exports/{kind}")
    def export_evidence(rid: str, kind: Literal["odcs", "openlineage"]):
        data = insights_for(rid)["exports"].get(kind)
        if data is None:
            raise HTTPException(404, "Export unavailable for this SQL")
        body, mime, ext = (
            (odcs_to_yaml(data), "application/yaml", "yaml")
            if kind == "odcs"
            else (encode(data), "application/json", "json")
        )
        return Response(
            body,
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{kind}-{rid}.{ext}"'
            },
        )

    @app.get("/v1/runs/{rid}/events")
    async def timeline(rid: str, request: Request,
                       last_event_id: Annotated[int, Header(alias="Last-Event-ID", ge=0, le=2147483647)] = 0,
                       after: int = Query(0, ge=0, le=2147483647), poll: bool = False):
        cursor = max(after, last_event_id)
        first = await asyncio.to_thread(store().events, rid, cursor)
        if poll:
            return {"events": first[0], "terminal": first[1], "version": first[2]}

        async def stream():
            position = cursor
            page = first
            idle = 0
            while not await request.is_disconnected():
                rows, terminal, version = page
                for event in rows:
                    position = event["sequence"]
                    yield f"id: {position}\nevent: {event['kind']}\ndata: {encode(event)}\n\n"
                if terminal and position >= version:
                    break
                if position >= version:
                    idle = 0 if rows else idle + 1
                    if idle >= 15:
                        yield ": keepalive\n\n"
                        idle = 0
                    # Wake immediately on commit notifications (fallback timeout covers cross-process PG workers).
                    seen = store().event_token()
                    await asyncio.to_thread(store().wait_for_event, seen, 1.0)
                page = await asyncio.to_thread(store().events, rid, position)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/runs/{rid}/evidence/{ref}")
    def evidence(rid: str, ref: Literal["source_control", "version_comparison", "affected_keys"],
                 offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        item = store().read(rid)
        if "evidence" not in item:
            raise Conflict("Evidence unavailable")
        data = item["evidence"]
        rows = {"source_control": [data.get("source_control_cents")],
                "version_comparison": [data.get("matrix_cents")], "affected_keys": data["row_diff"]}[ref]
        return {"ref": ref, "sql": data["sql"] if ref == "version_comparison" else None,
                    "snapshot_hash": data["input_sha256"]["snapshot"], "baseline": data["baseline_period"],
                    "current": data["current_period"], "row_count": len(rows), "rows": rows[offset:offset+limit]}

    @app.post("/v1/runs/{rid}/cancel")
    def cancel(rid: str, key: Key, body: dict | None = None):
        if body:
            raise HTTPException(422, "Expected empty body")
        return change(key, ["cancel", rid], {}, lambda: store().cancel(rid))

    def linked(rid, key, kind, body):
        if body:
            raise HTTPException(422, "Expected empty body")

        def submit():
            item = store().load(rid)
            if "report" not in item or (kind == "proposal" and not eligible(item)):
                raise Conflict("Run is not eligible")
            return store().enqueue(item["incident_id"], item["options"], rid, kind)
        return change(key, [kind, rid], {}, submit)

    @app.post("/v1/runs/{rid}/replay", status_code=202)
    def replay(rid: str, key: Key, body: dict | None = None):
        return linked(rid, key, "replay", body)

    @app.post("/v1/runs/{rid}/proposals", status_code=202)
    def proposal(rid: str, key: Key, body: dict | None = None):
        return linked(rid, key, "proposal", body)

    @app.get("/v1/proposals/{pid}")
    def get_proposal(pid: str):
        with store().transaction():
            item = checked(store(), pid)
            target = destination(item)
            if target:
                item["destination"] = target
                item["configured_hash"] = fingerprint(target)
                if (item.get("decision", {}).get("destination") == target
                        and item["decision"]["actor"] == target["reviewer"]):
                    item["destination_hash"] = fingerprint(target)
            if "publication" in item:
                item["publication"].pop("lease", None)
            return public(item)

    @app.post("/v1/proposals/{pid}/decisions")
    def review(pid: str, body: Decision, key: Key):
        result = change(key, ["decision", pid], body.model_dump(), lambda: decide(store(), pid, body))
        if result["state"] == "stale":
            raise Conflict("Proposal expired or inputs changed. Validate again.")
        return result

    @app.post("/v1/proposals/{pid}/draft-pr", status_code=202)
    def request_draft(pid: str, body: DraftRequest, key: Key):
        result = change(key, ["draft-pr", pid], body.model_dump(), lambda: enqueue(store(), pid, body))
        if result["state"] == "stale":
            raise Conflict("Proposal expired or changed")
        return result

    @app.get("/v1/proposals/{pid}/patch")
    def patch(pid: str, format: Literal["diff", "git", "base"] = "git"):
        item = get_proposal(pid)
        if item["state"] not in {"approved", "publishing", "published"}:
            raise Conflict("An active approval is required")
        verify(item)
        if format == "diff":
            content, filename = item["proposal"]["sql_diff"].encode(), "reviewed.diff"
        else:
            try:
                export = build_export(item)
            except OSError:
                raise HTTPException(503, "Git is required for this export") from None
            content, filename = ((export.patch, "0001-dii.patch") if format == "git"
                                 else (export.base_zip, "incident-base.zip"))
        with store().transaction():
            latest = checked(store(), pid)
            verify(latest)
            if latest["decision"] != item["decision"]:
                raise Conflict("Approval changed")
            store().event(latest, "exported", role="reviewer", format=format)
        return StreamingResponse(iter([content]), media_type="application/octet-stream",
                                 headers={"Content-Disposition": "attachment; filename=" + filename,
                                          "Cache-Control": "no-store"})

    web = Path(__file__).parent / "web"
    app.mount("/assets", StaticFiles(directory=web / "dist", check_dir=False), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard():
        from fastapi.responses import FileResponse
        return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--local", action="store_true")
    target.add_argument("--postgres", action="store_true")
    parser.add_argument("--db", type=Path, default=Path("runs/service.sqlite"))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workers", type=int, choices=range(5), default=1)
    parser.add_argument("--worker-only", action="store_true")
    args = parser.parse_args()
    if args.postgres:
        location = os.environ.get("DII_DATABASE_URL")
        if not location:
            parser.error("Set DII_DATABASE_URL for PostgreSQL")
    else:
        args.db.parent.mkdir(exist_ok=True, parents=True)
        location = str(args.db.resolve())
    if sys.platform == "win32":
        driver = Path(sys.prefix) / "dii-driver"
        cached = Path.home() / "AppData/Local/com.getdbt/adbc/x86_64-pc-windows-msvc/adbc_driver_duckdb-1.5.4.dll"
        if cached.is_file() and not (driver / "duckdb.dll").exists():
            driver.mkdir(exist_ok=True)
            shutil.copyfile(cached, driver / "duckdb.dll")
        if driver.is_dir():
            os.environ["PATH"] = str(driver) + os.pathsep + os.environ["PATH"]

    async def serve():
        if args.worker_only:
            async with backend(location, args.postgres) as (store, saver):
                await worker(store, saver)
        else:
            api = create_app(location, args.postgres, args.workers)
            await uvicorn.Server(uvicorn.Config(api, host="127.0.0.1", port=args.port)).serve()

    asyncio.run(serve(), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)


if __name__ == "__main__":
    main()
