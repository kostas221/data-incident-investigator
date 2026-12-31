"""Exercise the API, durable checkpoints and queue against real database drivers."""
import asyncio
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from serve import create_app
from service_store import ATTEMPTS, LostLease, Store
from service_worker import backend, catalog, execute, prune_checkpoint, workflow


def headers(key=None):
    return {"Idempotency-Key": key or uuid4().hex}


def submit(client, preset="shop", route="team"):
    incident = client.post("/v1/incidents", json={"preset": preset}, headers=headers())
    assert incident.status_code == 201, incident.text
    path = "/v1/incidents/" + incident.json()["incident_id"] + "/runs"
    run = client.post(path, json={"route": route}, headers=headers())
    assert run.status_code == 202, run.text
    return run.json()["url"]


def client(location, pg=False, workers=1):
    return TestClient(create_app(location, pg, workers), backend_options={"loop_factory": asyncio.SelectorEventLoop})


def enqueue(store):
    with store.transaction():
        incident = store.incident(catalog()[0])
        return store.enqueue(incident["incident_id"], {"route": "rules"})["run_id"]


def expire(store, rid):
    with store.transaction():
        store.sql("UPDATE dii_jobs SET available=0 WHERE run_id=?", rid)


async def recovery(location, pg, boundary='collect'):
    async with backend(location, pg) as (store, saver):
        rid = enqueue(store)
        job, token = store.claim()
        config = {"configurable": {"thread_id": rid}}
        graph = workflow(saver, store, job, token)
        await graph.ainvoke({"run_id": rid}, config, interrupt_after=[boundary], durability="sync")
        assert (await graph.aget_state(config)).next == {"collect": ("investigate",), "investigate": ("verify",), "verify": ()}[boundary]
        assert not await prune_checkpoint(store, saver, rid)
        expire(store, rid)
    async with backend(location, pg) as (store, saver):
        job, token = store.claim()
        with patch("service_worker.analyze_incident", side_effect=AssertionError("repeated collection")):
            if boundary == "collect":
                await execute(store, saver, job, token)
            else:
                with patch("service_worker.Investigation", side_effect=AssertionError("repeated investigation")):
                    await execute(store, saver, job, token)
        assert store.read(rid)["state"] == "complete"
        assert store.read(rid)["attempt"] == 2
        assert (await saver.aget_tuple(config)).checkpoint["channel_values"]["report"]["verdict"] == "complete"
        assert await prune_checkpoint(store, saver, rid)
        assert await saver.aget_tuple(config) is None
        assert store.read(rid)["state"] == "complete"


def api_roundtrip(location, pg):
    with client(location, pg, 0) as c:
        incident = c.post("/v1/incidents", json={"preset": "shop"}, headers=headers()).json()
        path = "/v1/incidents/" + incident["incident_id"] + "/runs"
        key = headers()

        def run(_):
            return c.post(path, json={"route": "team"}, headers=key)

        with ThreadPoolExecutor(4) as executor:
            runs = list(executor.map(run, range(4)))
        assert all(r.status_code == 202 and r.json() == runs[0].json() for r in runs)
        assert c.post(path, json={"route": "single"}, headers=key).status_code == 409
        url = runs[0].json()["url"]
        assert c.get(url).json()["state"] == "queued"
    with client(location, pg, 2) as c:
        events = c.get(url + "/events")
        assert events.headers["content-type"].startswith("text/event-stream")
        assert "event: recheck" in events.text and "event: complete" in events.text
        result = c.get(url).json()
        assert result["report"]["residual_cents"] == 0
        assert result["report"]["rechecks"] == 1
        assert "evidence" not in result
        data = c.get(url + "/evidence/affected_keys?limit=2&offset=1").json()
        assert len(data["rows"]) == 2 and data["row_count"] == 60
        replay = c.post(url + "/replay", headers=headers()).json()["url"]
        assert "event: replayed" in c.get(replay + "/events").text
        assert c.get(replay).json()["parent_run_id"] == result["id"]
        replayed = c.get(replay).json()["report"]
        assert replayed["source_run_id"] == result["id"]
        assert replayed["calls"] == [] and replayed["rechecks"] == 0
        assert replayed["accepted_effects"] == result["report"]["accepted_effects"]
        assert not any(replayed["budget"].values())
    with client(location, pg, 0) as c:
        assert c.get(url).json() == result
        page = c.get(url + "/events?poll=true").json()
        assert [e["sequence"] for e in page["events"]] == list(range(1, result["version"] + 1))
        assert page["terminal"]
        tail = c.get(url + "/events", headers={"Last-Event-ID": str(result["version"] - 1)})
        assert tail.text.count("data: ") == 1 and "event: complete" in tail.text


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.location = str(Path(tmp.name) / "service.sqlite")

    def test_api_roundtrip(self):
        api_roundtrip(self.location, False)

    def test_recover_from_checkpoint(self):
        for step in ("collect", "investigate", "verify"):
            asyncio.run(recovery(self.location, False, step))

    @unittest.skipUnless(os.getenv("DII_TEST_POSTGRES"), "Requires a dedicated PostgreSQL test database")
    def test_postgres(self):
        db = os.environ["DII_TEST_POSTGRES"]
        for step in ("collect", "investigate", "verify"):
            asyncio.run(recovery(db, True, step), loop_factory=asyncio.SelectorEventLoop)
        reader = Store(db, True)
        self.addCleanup(reader.close)
        writer = Store(db, True)
        self.addCleanup(writer.close)
        seen = reader.event_token()
        rid = enqueue(writer)
        self.assertGreater(reader.wait_for_event(seen, 3), seen)
        with writer.transaction():
            writer.cancel(rid)
        api_roundtrip(db, True)

    def test_cancel_validation_and_missing(self):
        with client(self.location, workers=0) as c:
            self.assertEqual(len(c.get("/v1/projects").json()), 2)
            for bad in ({"preset": "other"}, {"preset": "shop", "sql": "select 1"}):
                self.assertEqual(c.post("/v1/incidents", json=bad, headers=headers()).status_code, 422)
            self.assertEqual(c.post("/v1/incidents", json={"preset": "shop"}).status_code, 422)
            self.assertEqual(c.get("/v1/runs/no/events").status_code, 404)
            url = submit(c)
            self.assertEqual(c.post(url + "/cancel", headers=headers()).json()["state"], "cancelled")
            self.assertEqual(c.post(url + "/proposals", headers=headers()).status_code, 409)
            self.assertEqual(c.post(url + "/replay", headers=headers()).status_code, 409)
            self.assertIn("event: cancelled", c.get(url + "/events").text)
            self.assertIsNone(c.app.state.store.claim())

    def test_lease_fencing_and_limit(self):
        first, second = Store(self.location), Store(self.location)
        self.addCleanup(first.db.close)
        self.addCleanup(second.db.close)
        rid = enqueue(first)
        _, token = first.claim()
        first.beat(rid, token)
        self.assertIsNone(second.claim())
        for _ in range(ATTEMPTS - 1):
            expire(first, rid)
            self.assertIsNotNone(second.claim())
        with self.assertRaises(LostLease):
            first.advance(rid, token, "complete")
        expire(first, rid)
        self.assertIsNone(first.claim())
        self.assertEqual(second.read(rid)["state"], "failed")

    def test_invoice_proposal(self):
        with client(self.location) as c:
            url = submit(c, "invoices-b01", "rules")
            self.assertIn("event: complete", c.get(url + "/events").text)
            proposal = c.post(url + "/proposals", headers=headers()).json()
            timeline = c.get("/v1/runs/" + proposal["proposal_id"] + "/events")
            self.assertIn("event: ready_for_review", timeline.text)
            result = c.get(proposal["url"]).json()
            self.assertEqual(result["proposal"]["predicted_change_cents"], -19500)
            self.assertEqual(result["source_report_hash"], c.get(url).json()["report_hash"])
            self.assertEqual(result["proposal"]["logical_snapshot_sha256"],
                             c.get(url).json()["report"]["logical_snapshot_sha256"])
            path = proposal["url"]
            data = result["proposal"]
            self.assertIn("source_relation", data["ast_diff"]["after"])
            self.assertEqual(c.get(path + "/patch").status_code, 409)
            body = {"actor": "Test reviewer", "decision": "approve", "proposal_hash": data["id"]}
            def decide(value, key=None):
                return c.post(path + "/decisions", json=value, headers=headers(key))
            self.assertEqual(decide(body | {"proposal_hash": "0"*64}).status_code, 409)
            self.assertEqual(decide(body | {"actor": "  "}).status_code, 422)
            self.assertEqual(decide(body, "review").json()["state"], "approved")
            self.assertEqual(decide(body, "review").status_code, 200)
            self.assertEqual(decide(body | {"decision": "reject"}).status_code, 409)
            self.assertEqual(c.get(path + "/patch?format=diff").text, data["sql_diff"])
            exported = c.get(path + "/patch")
            self.assertEqual(exported.status_code, 200)
            self.assertTrue(exported.content.startswith(b"From "))
            for name in data["allowed_paths"]:
                self.assertIn(("diff --git a/" + name).encode(), exported.content)
            self.assertTrue(c.get(path + "/patch?format=base").content.startswith(b"PK"))
            events = c.get("/v1/runs/" + proposal["proposal_id"] + "/events?poll=true").json()
            self.assertEqual(sum(e["kind"] == "approved" for e in events["events"]), 1)
            with patch("review.current", return_value=False):
                self.assertEqual(c.get(path + "/patch").status_code, 409)
            self.assertEqual(c.get(path).json()["state"], "stale")

    def test_dashboard_history_and_rejection(self):
        with client(self.location, workers=0) as c:
            self.assertIn("/assets/app.js", c.get("/").text)
            self.assertEqual(c.get("/assets/app.js").status_code, 200)
            self.assertEqual(c.get("/v1/runs").json(), [])
            parent = submit(c).split("/")[-1]
            s = c.app.state.store
            with s.transaction():
                item = s.enqueue(s.load(parent)["incident_id"], {}, parent, "proposal")
                s.finish(s.load(item["proposal_id"]), "ready_for_review", proposal={"id": "a"*64})
            path = item["url"]
            with patch("review.current", return_value=True):
                body = {"actor": "Reviewer", "proposal_hash": "a"*64, "decision": "reject"}
                self.assertEqual(c.post(path + "/decisions", json=body, headers=headers()).json()["state"], "rejected")
            self.assertEqual(c.get(path + "/patch").status_code, 409)
            pages = [c.get(f"/v1/runs?limit=1&offset={i}").json()[0] for i in range(2)]
            self.assertEqual({row["id"] for row in pages}, {parent, item["proposal_id"]})
            row = next(row for row in pages if row["id"] == item["proposal_id"])
            self.assertEqual(row["decision"]["actor"], "Reviewer")
            self.assertNotIn("proposal", row)
        with client(self.location, workers=0) as c:
            self.assertEqual(c.get(path).json()["state"], "rejected")

    def test_partial_run_blocks_review(self):
        with client(self.location) as c:
            iid = c.post("/v1/incidents", json={"preset":"shop"}, headers=headers()).json()["incident_id"]
            path = f"/v1/incidents/{iid}/runs"
            body = {"route":"team","timeout_worker":"pipeline"}
            run = c.post(path, json=body, headers=headers()).json()["url"]
            self.assertIn("event: partial", c.get(run + "/events").text)
            self.assertEqual(c.get(run).json()["report"]["residual_cents"], -1100000)
            self.assertIsNone(c.get(run).json()["report"]["attribution"])
            self.assertEqual(c.post(run + "/proposals", headers=headers()).status_code, 409)

    def test_tampered_parent_stops_before_remediation(self):
        with client(self.location) as c:
            path = submit(c)
            self.assertIn("event: complete", c.get(path + "/events").text)
            store = c.app.state.store
            with store.transaction():
                item = store.load(path.split("/")[-1])
                item["evidence"]["row_diff"].pop()
                store.event(item, "test_mutation")
            with patch("service_worker.remediate") as sandbox:
                proposal = c.post(path + "/proposals", headers=headers()).json()
                events = c.get("/v1/runs/" + proposal["proposal_id"] + "/events")
                self.assertIn("event: failed", events.text)
                sandbox.assert_not_called()
