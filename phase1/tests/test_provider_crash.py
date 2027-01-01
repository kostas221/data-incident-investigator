"""Kill real workers while an independent loopback server tracks deliveries."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread

from provider_profile import MODEL
from service_store import Store, fingerprint
from service_worker import catalog
from tests.test_agents import call
from tests.test_hybrid_service import fake
from tests.test_service import expire


def tool_calls(payload):
    messages = payload["messages"]
    names = {tool["function"]["name"] for tool in payload["tools"]}
    reads = {"control", "staged_daily", "published_rows", "staged_rows"}
    if reads <= names:
        return [call(n) for n in sorted(reads)]
    if (
        any(
            m["role"] == "tool" and json.loads(m["content"])["tool"] == "staged_rows"
            for m in messages
        )
        and "submit" in names
    ):
        return [
            call(
                "submit",
                control_status="verified",
                citations=sorted(reads),
                changes=[{"key": "group0", "reason": "missing"}],
            )
        ]
    role = (
        "data"
        if (
            "control" in names
            or any(
                m["role"] == "tool" and json.loads(m["content"])["tool"] == "control"
                for m in messages
            )
        )
        else "pipeline"
    )
    return fake(role, messages, payload["tools"], 0)[0]


@contextmanager
def fake_http(marker, hold_response):
    received = Counter()
    release = Event()
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if (
                self.path != "/chat/completions"
                or self.headers.get("Authorization") != "Bearer test-only-loopback"
            ):
                self.send_error(400)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                first = not received
                received[fingerprint(payload)] += 1
            if hold_response and first:
                marker.touch()
                release.wait(timeout=45)
                return
            content = json.dumps(
                {
                    "model": MODEL,
                    "service_tier": "default",
                    "usage": {"prompt_tokens": 20, "completion_tokens": 15},
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {"tool_calls": tool_calls(payload)},
                        }
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", received, release
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=5)


class ProviderCrashTests(unittest.TestCase):
    def test_sqlite_crash_matrix(self):
        self.matrix(False)

    @unittest.skipUnless(os.getenv("DII_TEST_POSTGRES"), "Dedicated database required")
    def test_postgres_crash_matrix(self):
        self.matrix(True)

    def matrix(self, postgres):
        for boundary, sent, reserved, settled, terminal, total in (
            ("before_reserve", 0, 0, 0, "complete", 2),
            ("after_reserve", 0, 1, 0, "failed", 0),
            ("request_received", 1, 1, 0, "failed", 1),
            ("after_receipt", 1, 1, 1, "complete", 2),
            ("team_receipts", 2, 2, 2, "complete", 4),
            ("before_report", 2, 2, 2, "complete", 2),
        ):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as tmp:
                self.check_crash(
                    Path(tmp),
                    postgres,
                    boundary,
                    sent,
                    reserved,
                    settled,
                    terminal,
                    total,
                )

    def check_crash(
        self, folder, postgres, boundary, sent, reserved, settled, terminal, total
    ):
        location = (
            os.environ["DII_TEST_POSTGRES"]
            if postgres
            else str(folder / "service.sqlite")
        )
        store = Store(location, postgres)
        marker = folder / "paused"
        try:
            with store.transaction():
                iid = store.incident(catalog()[0])["incident_id"]
                rid = store.enqueue(
                    iid,
                    {
                        "route": "team" if boundary == "team_receipts" else "single",
                        "mode": "hybrid",
                    },
                )["run_id"]
            with fake_http(marker, boundary == "request_received") as (
                origin,
                received,
                release,
            ):
                env = dict(
                    os.environ,
                    DII_CRASH_DB=location,
                    DII_CRASH_POSTGRES=str(int(postgres)),
                    DII_ENABLE_HYBRID="1",
                    DII_COST_CAMPAIGN="crash-" + rid,
                    TMP=str(folder),
                    TEMP=str(folder),
                    TMPDIR=str(folder),
                )

                def command(phase):
                    return [
                        sys.executable,
                        "-B",
                        "-m",
                        "tests.crash_worker",
                        origin,
                        phase,
                        str(marker),
                    ]

                log = folder / "worker.log"
                with (
                    log.open("wb") as stream,
                    subprocess.Popen(
                        command(boundary),
                        env=env,
                        stdout=stream,
                        stderr=subprocess.STDOUT,
                    ) as child,
                ):
                    try:
                        deadline = time.monotonic() + 35
                        while (
                            not marker.exists()
                            and child.poll() is None
                            and time.monotonic() < deadline
                        ):
                            time.sleep(0.03)
                        self.assertTrue(
                            marker.exists(),
                            log.read_text(encoding="utf-8", errors="replace"),
                        )
                        self.assertIsNone(child.poll())
                    finally:
                        if child.poll() is None:
                            child.kill()
                        child.wait(timeout=10)
                        release.set()
                self.assertNotEqual(child.returncode, 0)
                self.assertEqual(received.total(), sent)
                self.assertEqual(self.journal_counts(store, rid), (reserved, settled))
                self.assertEqual(store.read(rid)["state"], "running")
                # Advance the real lease predicate after the process has died,
                # without waiting for its full wall-clock interval.
                expire(store, rid)
                resumed = subprocess.run(
                    command("resume"),
                    env=env,
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(
                    resumed.returncode, 0, resumed.stderr.decode(errors="replace")
                )
                run = store.read(rid)
                self.assertEqual(run["attempt"], 2)
                self.assertEqual(run["state"], terminal, run.get("error"))
                self.assertEqual(received.total(), total)
                self.assertEqual(
                    len(received),
                    total,
                    "The fake provider received a duplicate request",
                )
                if terminal == "failed":
                    self.assertEqual(run["error"], "UncertainCharge")
                    self.assertEqual(self.journal_counts(store, rid), (1, 0))
                    with store.transaction(False):
                        held = store.sql(
                            "SELECT reserved,actual FROM dii_cost_reservations WHERE id=?",
                            f"run/{rid}/single-0",
                        ).fetchone()
                    self.assertEqual(held, (7500, None))
                else:
                    self.assertTrue(run["report"]["hybrid"]["verified"])
                    self.assertEqual(len(run["report"]["calls"]), total)
                    self.assertEqual(self.journal_counts(store, rid), (total, total))
                    events = store.events(rid, 0)[0]
                    self.assertEqual(
                        sum(event["kind"] == "llm_completed" for event in events), total
                    )
                    if boundary == "before_report":
                        self.assertTrue(
                            any(
                                event["kind"] == "checkpoint_restored"
                                for event in events
                            )
                        )
        finally:
            try:
                if "rid" in locals():
                    with store.transaction():
                        store.cancel(rid)
            finally:
                store.close()

    @staticmethod
    def journal_counts(store, rid):
        with store.transaction(False):
            return store.sql(
                "SELECT count(*),count(receipt) FROM dii_provider_calls WHERE run_id=?",
                rid,
            ).fetchone()
