"""Run both browser suites against separate disposable loopback APIs."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from serve import create_app
from tests.test_hybrid_service import fake


async def check_suite(spec):
    web = Path(__file__).parent / "web"
    if sys.platform == "win32":
        driver = Path(sys.prefix) / "dii-driver"
        legacy = web.parents[1] / ".venv/dii-driver"
        os.environ["PATH"] = os.pathsep.join(
            [str(driver), str(legacy), os.environ["PATH"]]
        )
    with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
        # Never route a browser acceptance test to the operator's destination.
        config = Path(folder) / "fixture.json"
        config.write_text(
            json.dumps(
                {
                    "preset": "invoices-b01",
                    "repository": "example/dii-fixture",
                    "repository_id": 123,
                    "base_sha": "a" * 40,
                    "reviewer": "UI test reviewer",
                }
            )
        )
        os.environ["DII_DEMO_CONFIG"] = str(config)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        report_path = Path(folder) / "playwright.json"
        api = create_app(str(Path(folder) / "test.sqlite"))
        server = uvicorn.Server(uvicorn.Config(api, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with httpx.AsyncClient(trust_env=False) as http, asyncio.timeout(30):
                while True:
                    if task.done():
                        await task
                        raise RuntimeError("Test server stopped before readiness")
                    if server.started and (await http.get(base + "/health")).is_success:
                        break
                    await asyncio.sleep(0.05)
            code = await asyncio.to_thread(
                subprocess.call,
                [
                    "node",
                    "node_modules/@playwright/test/cli.js",
                    "test",
                    spec,
                    "--reporter=list,json",
                ],
                cwd=web,
                env=dict(
                    os.environ,
                    DII_TEST_URL=base,
                    DII_MOCK_URL=base,
                    DII_FAKE_TARGET="1",
                    PLAYWRIGHT_JSON_OUTPUT_FILE=str(report_path),
                ),
            )
            if code:
                raise RuntimeError(f"{spec} failed with exit code {code}")
            report = json.loads(report_path.read_bytes())
            stats = report["stats"]
            if not stats["expected"] or any(
                stats[key] for key in ("skipped", "unexpected", "flaky")
            ):
                raise RuntimeError(
                    f"{spec} must pass without skipped or flaky tests: {stats}"
                )
        finally:
            server.should_exit = True
            await task


async def check():
    for spec, hybrid in (("dashboard.spec.ts", False), ("hybrid.spec.ts", True)):
        with (
            patch.dict(os.environ, DII_ENABLE_HYBRID="1" if hybrid else "0"),
            patch("hybrid_worker.provider", side_effect=fake),
        ):
            await check_suite(spec)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
