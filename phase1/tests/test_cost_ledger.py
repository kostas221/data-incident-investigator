import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import patch
from uuid import uuid4

import httpx

from cost_ledger import (
    BudgetExceeded,
    BudgetLimits,
    EvaluationCosts,
    reserve_cost,
    settle_cost,
)
from hybrid_worker import UncertainCharge, dispatch
from provider_profile import MODEL
from quality.model_eval import API
from service_store import Conflict, Store


class CostLedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / "cost.sqlite"
        self.project = uuid4().hex
        self.campaign = uuid4().hex

    def test_sqlite_dispatch_contention(self):
        self.check_dispatch_contention(self.path, False)

    @unittest.skipUnless(os.getenv("DII_TEST_POSTGRES"), "Dedicated database required")
    def test_postgres_dispatch_contention(self):
        self.check_dispatch_contention(os.environ["DII_TEST_POSTGRES"], True)

    def check_dispatch_contention(self, location, postgres):
        with ExitStack() as stack:
            stores = [Store(location, postgres) for _ in range(4)]
            for store in stores:
                stack.callback(store.close)
            store = stores[0]
            with store.transaction():
                iid = store.incident({"project_id": self.project})["incident_id"]
                jobs = [
                    store.enqueue(iid, {"mode": "hybrid"})["run_id"] for _ in range(32)
                ]

            def cancel_jobs():
                with store.transaction():
                    for run in jobs:
                        store.cancel(run)

            stack.callback(cancel_jobs)
            leases = {}
            for _ in jobs:
                job, token = store.claim()
                leases[job["id"]] = token
            start = Barrier(32)
            received = []
            lock = Lock()

            def provider(*args):
                with lock:
                    received.append(args)
                raise TimeoutError("receipt lost")

            def attempt(pair):
                i, run = pair
                start.wait(timeout=10)
                try:
                    dispatch(
                        stores[i % len(stores)], run, leases[run], "data-0", request
                    )
                except (UncertainCharge, BudgetExceeded) as exc:
                    return type(exc)

            request = ("data", [], [], time.monotonic() + 30, "test")
            limits = {
                "DII_COST_PROJECT_LIMIT": "15000",
                "DII_COST_DAILY_LIMIT": "15000",
                "DII_COST_CAMPAIGN_LIMIT": "15000",
                "DII_COST_CAMPAIGN": self.campaign,
            }
            with (
                patch.dict(os.environ, limits),
                patch("hybrid_worker.provider", side_effect=provider),
                ThreadPoolExecutor(32) as pool,
            ):
                outcomes = list(pool.map(attempt, enumerate(jobs)))
                self.assertEqual(outcomes.count(UncertainCharge), 2)
                self.assertEqual(outcomes.count(BudgetExceeded), 30)
                accepted = jobs[outcomes.index(UncertainCharge)]
                with self.assertRaises(UncertainCharge):
                    dispatch(store, accepted, leases[accepted], "data-0", request)
            self.assertEqual(len(received), 2)
            with store.transaction(False):
                self.assertEqual(
                    store.sql(
                        "SELECT count(*),sum(reserved),count(actual) FROM dii_cost_reservations WHERE project_id=?",
                        self.project,
                    ).fetchone(),
                    (2, 15000, 0),
                )
                self.assertEqual(
                    store.sql(
                        "SELECT count(*) FROM dii_provider_calls WHERE run_id IN "
                        "(SELECT id FROM dii_runs WHERE incident_id=?)",
                        iid,
                    ).fetchone()[0],
                    2,
                )

    def test_utc_rollover_idempotent_settlement_and_campaign_across_projects(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        limits = BudgetLimits(project=30, day=10, campaign=20)
        at = datetime(2027, 1, 2, 1, tzinfo=timezone(timedelta(hours=2)))

        def reserve(name, project="p", campaign="c", at=at):
            with store.transaction():
                reserve_cost(store, name, project, campaign, 10, limits=limits, at=at)

        reserve("first")
        with self.assertRaisesRegex(BudgetExceeded, "project_day"):
            reserve("same_utc_day", at=at.astimezone(UTC))
        reserve("next_day", at=at + timedelta(hours=2))
        with self.assertRaisesRegex(BudgetExceeded, "campaign"):
            reserve("other_project", project="q")
        with store.transaction():
            settle_cost(store, "first", 0)
            settle_cost(store, "first", 0)
        with self.assertRaises(Conflict), store.transaction():
            settle_cost(store, "first", 1)
        reserve("other_project", project="q")
        with store.transaction(False):
            self.assertEqual(
                store.sql(
                    "SELECT utc_day,actual FROM dii_cost_reservations WHERE id='first'"
                ).fetchone(),
                ("2027-01-01", 0),
            )
            self.assertEqual(
                store.sql(
                    "SELECT used FROM dii_cost_buckets WHERE scope='project' AND bucket='p'"
                ).fetchone()[0],
                10,
            )

    def test_evaluation_and_worker_use_the_same_budget(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        calls = []

        def reply(request):
            calls.append(request)
            return httpx.Response(
                200,
                json={
                    "model": MODEL,
                    "usage": {"prompt_tokens": 40, "completion_tokens": 8},
                    "choices": [
                        {"finish_reason": "stop", "message": {"tool_calls": []}}
                    ],
                },
            )

        with store.transaction():
            iid = store.incident({"project_id": self.project})["incident_id"]
            rid = store.enqueue(iid, {"mode": "hybrid"})["run_id"]
        _, token = store.claim()
        with (
            patch.dict(
                os.environ,
                {
                    "DII_COST_CAMPAIGN_LIMIT": "7500",
                    "DII_COST_CAMPAIGN": self.campaign,
                },
            ),
            httpx.Client(transport=httpx.MockTransport(reply)) as client,
            patch("hybrid_worker.provider") as provider,
        ):
            api = API(
                client,
                "gpt-5.4-mini",
                EvaluationCosts(store, self.project, self.campaign),
            )
            api("data", [], [], time.monotonic() + 20)
            with self.assertRaisesRegex(BudgetExceeded, "campaign"):
                dispatch(
                    store,
                    rid,
                    token,
                    "data-0",
                    ("data", [], [], time.monotonic() + 20, "test"),
                )
            provider.assert_not_called()
        self.assertEqual(len(calls), 1)
        with store.transaction(False):
            self.assertGreater(
                store.sql(
                    "SELECT actual FROM dii_cost_reservations WHERE project_id=?",
                    self.project,
                ).fetchone()[0],
                0,
            )

    def test_confirmed_overage_is_recorded_and_blocks_future_requests(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        with store.transaction():
            reserve_cost(
                store,
                "overage",
                self.project,
                self.campaign,
                9,
                limits=BudgetLimits(100, 100, 10),
            )
            settle_cost(store, "overage", 11)
        with self.assertRaisesRegex(BudgetExceeded, "campaign"), store.transaction():
            reserve_cost(
                store,
                "after-overage",
                self.project,
                self.campaign,
                1,
                limits=BudgetLimits(100, 100, 10),
            )
        with store.transaction(False):
            self.assertEqual(
                store.sql(
                    "SELECT reserved,actual FROM dii_cost_reservations WHERE project_id=?",
                    self.project,
                ).fetchall(),
                [(9, 11)],
            )

    def test_worker_rate_limit_is_recorded_without_retry_or_settlement(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        with store.transaction():
            iid = store.incident({"project_id": self.project})["incident_id"]
            rid = store.enqueue(iid, {"mode": "hybrid"})["run_id"]
        _, token = store.claim()
        request = ("data", [], [], time.monotonic() + 30, "test")
        with patch(
            "hybrid_worker.provider", side_effect=ValueError("rate_limited")
        ) as provider:
            for _ in range(2):
                with self.assertRaises(UncertainCharge):
                    dispatch(store, rid, token, "data-0", request)
            provider.assert_called_once()
        events, _, _ = store.events(rid, 0)
        unconfirmed = [e for e in events if e["kind"] == "llm_unconfirmed"]
        self.assertEqual([e["payload"]["reason"] for e in unconfirmed], ["rate_limited"])
        with store.transaction(False):
            self.assertIsNone(store.sql(
                "SELECT actual FROM dii_cost_reservations WHERE project_id=?", self.project,
            ).fetchone()[0])
