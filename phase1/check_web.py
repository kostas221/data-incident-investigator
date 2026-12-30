"""Run browser acceptance tests against an isolated loopback API and disposable SQLite DB."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import uvicorn

from serve import create_app


async def check():
    web = Path(__file__).parent / "web"
    if sys.platform == "win32":
        driver = Path(sys.prefix) / "dii-driver"
        legacy = web.parents[1] / ".venv/dii-driver"
        os.environ["PATH"] = os.pathsep.join([str(driver), str(legacy), os.environ["PATH"]])
    with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
        # Never route a browser acceptance test to the operator's destination.
        config = Path(folder) / "fixture.json"
        config.write_text(json.dumps({"preset": "invoices-b01", "repository": "example/dii-fixture",
                                          "repository_id": 123, "base_sha": "a"*40, "reviewer": "UI test reviewer"}))
        os.environ["DII_DEMO_CONFIG"] = str(config)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        api = create_app(str(Path(folder) / "test.sqlite"))
        server = uvicorn.Server(uvicorn.Config(api, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    raise RuntimeError("Test server failed")
                await asyncio.sleep(.05)
            return await asyncio.to_thread(
                subprocess.call,
                ["node", "node_modules/@playwright/test/cli.js", "test", "dashboard.spec.ts", "--reporter=list"],
                cwd=web, env=dict(os.environ, DII_TEST_URL=f"http://127.0.0.1:{port}", DII_FAKE_TARGET="1"),
            )
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
