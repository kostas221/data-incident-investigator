"""Run a disposable PostgreSQL cluster only. Optional --live spends up to $0.06."""

import argparse
import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from hybrid_worker import bundle, workflow
from service_worker import backend, catalog, execute
from tests.test_hybrid_service import fake
from tests.test_service import expire


async def exercise(dsn, restart, live):
    with (
        tempfile.TemporaryDirectory() as tmp,
        nullcontext() if live else patch("hybrid_worker.provider", side_effect=fake),
    ):
        async with backend(dsn, True) as (store, saver):
            with store.transaction():
                iid = store.incident(catalog()[1 if live else 0])["incident_id"]
                rid = store.enqueue(iid, {"route": "team", "mode": "hybrid"})["run_id"]
            job, token = store.claim()
            item, evidence = await asyncio.to_thread(bundle, job, Path(tmp))
            graph, binding, _ = workflow(saver, store, job, token, item, evidence)
            config = {"configurable": {"thread_id": rid}}
            saved = await graph.ainvoke(
                {"binding": binding, "completed": {}},
                config,
                interrupt_after=["round"],
                durability="sync",
            )
            assert len(saved["completed"]) == 2

            def ping():
                with store.transaction(False):
                    return store.sql(
                        "SELECT pg_backend_pid(), pg_sleep(0.03)"
                    ).fetchone()[0]

            async def burst():
                return set(
                    await asyncio.gather(*(asyncio.to_thread(ping) for _ in range(24)))
                )

            pids = await burst()
            assert 1 < len(pids) <= 8
            await asyncio.to_thread(restart)
            after = await burst()
            assert 1 <= len(after) <= 8
            assert (await graph.aget_state(config)).values["completed"] == saved[
                "completed"
            ]
            expire(store, rid)
            job, token = store.claim()
            await execute(store, saver, job, token)
            run = store.read(rid)
            report = run["report"]
            assert run["attempt"] == 2
            calls = report["calls"]
            assert len({c["slot"] for c in calls}) == len(calls) <= 8
            assert report["budget"]["settled_micro_usd"] <= 60000
            result = {
                "state": run["state"],
                "attempt": run["attempt"],
                "pool_connections": [len(pids), len(after)],
                "requests_per_burst": 24,
                "checkpoint_slots": sorted(saved["completed"]),
                "calls": calls,
                "budget": report["budget"],
                "live": live,
                "diagnosis": report["hybrid"],
            }
            path = Path("runs") / ("pg-live.json" if live else "pg-restart.json")
            path.write_text(json.dumps(result, indent=2))
            print(path, run["state"], len(calls), report["budget"], flush=True)
            assert run["state"] == "complete"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("bin", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--suite", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dii_pg_") as tmp:
        base = Path(tmp)
        password = secrets.token_hex(24)
        pw = base / "pw"
        pw.write_text(password)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        data = base / "data"

        def command(name, *options):
            subprocess.run(
                [args.bin / name, "-D", data, *options],
                check=True,
                stdout=subprocess.DEVNULL,
            )

        command(
            "initdb",
            "-U",
            "diitest",
            "-A",
            "scram-sha-256",
            "--pwfile=" + str(pw),
            "-E",
            "UTF8",
            "--locale=C",
        )
        pw.unlink()

        def ctl(action):
            command(
                "pg_ctl",
                "-w",
                "-l",
                base / "server.log",
                "-m",
                "fast",
                "-o",
                f"-h 127.0.0.1 -p {port}",
                action,
            )

        ctl("start")
        try:
            dsn = f"postgresql://diitest:{password}@127.0.0.1:{port}/postgres"
            os.environ["DII_ENABLE_HYBRID"] = "1"
            asyncio.run(
                exercise(dsn, lambda: ctl("restart"), args.live),
                loop_factory=asyncio.SelectorEventLoop,
            )
            if args.suite:
                subprocess.run(
                    [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                    env=dict(os.environ, DII_TEST_POSTGRES=dsn, DII_ENABLE_HYBRID="0"),
                    check=True,
                )
        finally:
            ctl("stop")


if __name__ == "__main__":
    main()
