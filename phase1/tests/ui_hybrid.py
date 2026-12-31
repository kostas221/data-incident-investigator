"""Disposable loopback server for web/hybrid.spec.ts. Never uses OpenAI."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import uvicorn

from serve import create_app
from tests.test_hybrid_service import fake

if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, DII_ENABLE_HYBRID="1"),
        patch("hybrid_worker.provider", side_effect=fake),
    ):
        uvicorn.run(
            create_app(str(Path(tmp) / "ui.sqlite")),
            host="127.0.0.1",
            port=18764,
            log_level="warning",
        )
