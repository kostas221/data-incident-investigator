import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hybrid import format_key
from hybrid_worker import UncertainCharge, bundle, compact, dispatch, expand, workflow
from service_worker import backend, catalog, execute
from tests.test_agents import call
from tests.test_service import client, expire, headers


def fake(role, messages, options, deadline):
    if len(messages) == 2:
        names = (
            ["control", "staged_daily"]
            if role == "data"
            else ["published_rows", "request_staged_rows"]
        )
        calls = [call(n) for n in names]
    elif role == "data":
        calls = [
            call(
                "submit",
                control_status="verified",
                citations=["control", "staged_daily"],
            )
        ]
    else:
        calls = [
            call(
                "submit",
                changes=[{"key": "group0", "reason": "missing"}],
                citations=["published_rows", "request_staged_rows"],
            )
        ]
    return calls, {"role": role, "input": 20, "output": 15, "cost": 90}


def fake_invoice(role, messages, options, deadline):
    if len(messages) == 2:
        names = (
            ["control", "staged_daily"]
            if role == "data"
            else ["published_rows", "request_staged_rows"]
        )
        calls = [call(n) for n in names]
    elif role == "data":
        calls = [
            call(
                "submit",
                control_status="verified",
                citations=["control", "staged_daily"],
            )
        ]
    else:
        calls = [
            call(
                "submit",
                changes=[
                    {"key": "north/INV-42", "reason": "fanout"},
                    {"key": "south/INV-42", "reason": "fanout"},
                ],
                citations=["published_rows", "request_staged_rows"],
            )
        ]
    return calls, {"role": role, "input": 20, "output": 15, "cost": 90}


class HybridKeyCompaction(unittest.TestCase):
    def test_compaction_counts_duplicates_and_ignores_row_order(self):
        staged = [[str(i), "D", "2026-01-01", 100] for i in range(31)]
        staged.extend(
            [["same", "D", "2026-01-01", 200], ["same", "D", "2026-01-02", 300]]
        )
        duplicate = [7, "D", "2026-01-01", 100]
        text_key = ["7", "D", "2026-01-01", 100]
        staged.extend([duplicate, text_key])
        published = [duplicate, *reversed(staged)]
        packed, mapping = compact(
            [
                {"role": "tool", "content": json.dumps({"tool": name, "rows": rows})}
                for name, rows in (
                    ("staged_rows", staged),
                    ("published_rows", published),
                )
            ]
        )
        self.assertEqual(mapping, {"group0": [format_key(duplicate[:-2])]})
        summary = json.loads(packed[-1]["content"].split("changed. ", 1)[1])
        self.assertEqual(summary["group0"][:2], [1, 2])

    def test_composite_keys_survive_compaction_and_expansion(self):
        keys = [("a/b", "c"), ("a", "b/c")]
        published = [[str(i), "D", "2026-01-01", 100] for i in range(31)]
        staged = published + [[*key, "2026-01-01", 200] for key in keys]
        for tool in ("staged_rows", "request_staged_rows"):
            with self.subTest(tool=tool):
                packed, mapping = compact(
                    [
                        {
                            "role": "tool",
                            "content": json.dumps({"tool": name, "rows": rows}),
                        }
                        for name, rows in (
                            (tool, staged),
                            ("published_rows", published),
                        )
                    ]
                )
                for part in ("a/b", "b/c"):
                    self.assertNotIn(part, json.dumps(packed))
                calls = [
                    call("submit", changes=[{"key": "group0", "reason": "missing"}])
                ]
                expanded = expand(calls, mapping)
                changes = json.loads(expanded[0]["function"]["arguments"])["changes"]
                self.assertCountEqual(
                    changes,
                    [{"key": format_key(key), "reason": "missing"} for key in keys],
                )


class HybridService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = str(self.root / "api.db")

    def test_api(self):
        with patch.dict(os.environ, DII_ENABLE_HYBRID="0"), client(self.db) as c:
            iid = c.post(
                "/v1/incidents", json={"preset": "shop"}, headers=headers()
            ).json()["incident_id"]
            path = f"/v1/incidents/{iid}/runs"
            self.assertEqual(
                c.post(path, json={"mode": "hybrid"}, headers=headers()).status_code,
                403,
            )
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
            patch("hybrid_worker.provider", side_effect=fake) as api,
            client(self.db) as c,
        ):
            h = headers()
            url = c.post(path, json={"mode": "hybrid"}, headers=h).json()["url"]
            self.assertEqual(
                c.post(path, json={"mode": "hybrid"}, headers=h).json()["url"], url
            )
            self.assertIn("llm_completed", c.get(url + "/events").text)
            item = c.get(url).json()
            self.assertEqual(item["state"], "complete", str(item)[:600])
            self.assertEqual(api.call_count, 4)
            self.assertEqual(item["report"]["budget"]["settled_micro_usd"], 360)
            replay = c.post(url + "/replay", headers=headers()).json()["url"]
            c.get(replay + "/events")
            self.assertEqual(c.get(replay).json()["state"], "complete")
            self.assertEqual(api.call_count, 4)

    def test_recovery(self):
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
            patch("hybrid_worker.provider", side_effect=fake) as api,
        ):
            asyncio.run(self.restart(api))

    @unittest.skipUnless(os.getenv("DII_TEST_POSTGRES"), "Dedicated database required")
    def test_postgres_restart(self):
        self.db = os.environ["DII_TEST_POSTGRES"]
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
            patch("hybrid_worker.provider", side_effect=fake) as api,
        ):
            asyncio.run(self.restart(api, True), loop_factory=asyncio.SelectorEventLoop)

    def test_uncertain_is_never_retried(self):
        asyncio.run(self.uncertain())

    async def uncertain(self):
        async with backend(self.db, False) as (store, _):
            with store.transaction():
                iid = store.incident(catalog()[0])["incident_id"]
                rid = store.enqueue(iid, {"route": "team", "mode": "hybrid"})["run_id"]
            _, token = store.claim()
            request = ("data", [], [], time.monotonic() + 60, "context")
            with patch("hybrid_worker.provider", side_effect=TimeoutError) as api:
                for _ in range(2):
                    with self.assertRaises(UncertainCharge):
                        dispatch(store, rid, token, "data-0", request)
                self.assertEqual(api.call_count, 1)

    def test_hybrid_to_remediation_sandbox_and_approval(self):
        cases = (
            ("shop", fake, "case_004", 1_100_000),
            ("invoices-b01", fake_invoice, "B01", -19_500),
        )
        for preset, provider_fn, expected_case, expected_delta in cases:
            with self.subTest(preset=preset):
                db_path = str(self.root / f"flow_{preset}.db")
                with (
                    patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
                    patch("hybrid_worker.provider", side_effect=provider_fn),
                    client(db_path) as c,
                ):
                    iid = c.post(
                        "/v1/incidents", json={"preset": preset}, headers=headers()
                    ).json()["incident_id"]
                    run_url = c.post(
                        f"/v1/incidents/{iid}/runs",
                        json={"mode": "hybrid"},
                        headers=headers(),
                    ).json()["url"]
                    self.assertIn("event: complete", c.get(run_url + "/events").text)
                    run = c.get(run_url).json()
                    self.assertEqual(run["report"]["hybrid"]["case"], expected_case)
                    self.assertIn("proposals", run["allowed_actions"])

                    # Trigger SQL sandbox validation directly from the verified Hybrid run.
                    prop = c.post(run_url + "/proposals", headers=headers()).json()
                    pid = prop["proposal_id"]
                    prop_events = c.get(f"/v1/runs/{pid}/events").text
                    for ev in ("remediation_planned", "sql_replayed", "sandbox_check", "ready_for_review"):
                        self.assertIn(f"event: {ev}", prop_events)

                    detail = c.get(prop["url"]).json()
                    self.assertEqual(detail["state"], "ready_for_review")
                    data = detail["proposal"]
                    self.assertEqual(data["predicted_change_cents"], expected_delta)
                    self.assertEqual(data["source"]["run_id"], run["id"])
                    self.assertEqual(data["source"]["mode"], "hybrid")
                    self.assertEqual(data["source"]["report_hash"], run["report_hash"])
                    self.assertEqual(data["source"]["evidence_hash"], run["evidence_hash"])

                    # Approve and export Git patch + incident base ZIP.
                    self.assertEqual(c.get(prop["url"] + "/patch").status_code, 409)
                    decision = c.post(
                        prop["url"] + "/decisions",
                        json={"actor": "Hybrid reviewer", "decision": "approve", "proposal_hash": data["id"]},
                        headers=headers(),
                    )
                    self.assertEqual(decision.status_code, 200)
                    self.assertEqual(decision.json()["state"], "approved")
                    self.assertTrue(c.get(prop["url"] + "/patch").content.startswith(b"From "))
                    self.assertTrue(c.get(prop["url"] + "/patch?format=base").content.startswith(b"PK"))

                    # Tampering with parent hybrid run invalidates the approved proposal.
                    store = c.app.state.store
                    with store.transaction():
                        parent_item = store.load(run["id"])
                        parent_item["report"]["hybrid"]["changes"].pop()
                        store.event(parent_item, "test_mutation")
                    self.assertEqual(c.get(prop["url"] + "/patch").status_code, 409)
                    self.assertEqual(c.get(prop["url"]).json()["state"], "stale")

    def test_unverified_hybrid_report_cannot_enter_remediation(self):
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
            patch("hybrid_worker.provider", side_effect=fake),
            client(self.db) as c,
        ):
            iid = c.post("/v1/incidents", json={"preset": "shop"}, headers=headers()).json()["incident_id"]
            run_url = c.post(
                f"/v1/incidents/{iid}/runs", json={"mode": "hybrid"}, headers=headers()
            ).json()["url"]
            self.assertIn("event: complete", c.get(run_url + "/events").text)
            rid = run_url.split("/")[-1]
            store = c.app.state.store
            with store.transaction():
                item = store.load(rid)
                item["report"]["hybrid"]["verified"] = False
                store.event(item, "test_mutation")
            self.assertNotIn("proposals", c.get(run_url).json()["allowed_actions"])
            self.assertEqual(c.post(run_url + "/proposals", headers=headers()).status_code, 409)

    def test_completed_checkpoint_before_queue_commit(self):
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
            patch("hybrid_worker.provider", side_effect=fake) as api,
        ):
            asyncio.run(self.restart(api, final=True))

    async def restart(self, api, pg=False, final=False):
        async with backend(self.db, pg) as (store, saver):
            with store.transaction():
                iid = store.incident(catalog()[0])["incident_id"]
                rid = store.enqueue(iid, {"route": "team", "mode": "hybrid"})["run_id"]
            job, token = store.claim()
            item, evidence = bundle(job, self.root)
            graph, binding, _ = workflow(saver, store, job, token, item, evidence)
            config = {"configurable": {"thread_id": rid}}
            state = await graph.ainvoke(
                {"binding": binding, "completed": {}},
                config,
                interrupt_after=[] if final else ["round"],
                durability="sync",
            )
            self.assertEqual(len(state["completed"]), 4 if final else 2)
            self.assertEqual(api.call_count, 4 if final else 2)
            expire(store, rid)
        async with backend(self.db, pg) as (store, saver):
            job, token = store.claim()
            await execute(store, saver, job, token)
            self.assertEqual(store.read(rid)["state"], "complete")
            events = store.events(rid, 0)[0]
            self.assertEqual(sum(e["kind"] == "checkpoint_restored" for e in events), 1)
            self.assertEqual(sum(e["kind"] == "evidence_handoff" for e in events), 1)
            self.assertEqual(
                sum(
                    e["payload"]["input_tokens"]
                    for e in events
                    if e["kind"] == "llm_completed"
                ),
                80,
            )
            self.assertEqual(api.call_count, 4)
