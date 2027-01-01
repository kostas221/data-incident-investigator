"""Subprocess entry point for the provider crash recovery tests."""

import asyncio
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import Event, Lock
from unittest.mock import patch
from urllib.parse import urlsplit

import hybrid_worker
from service_store import Store
from service_worker import backend, work_once


async def run(location, postgres, origin, boundary, marker):
    endpoint = urlsplit(origin)
    if (
        endpoint.scheme != "http"
        or endpoint.hostname != "127.0.0.1"
        or not endpoint.port
    ):
        raise ValueError("The fake provider must be on loopback")

    def pause():
        marker.touch()
        Event().wait()

    reserve = hybrid_worker.reserve_cost
    dispatch = hybrid_worker.dispatch
    advance = Store.advance
    arrivals = 0
    lock = Lock()

    def before_reserve(*args, **kwargs):
        pause()
        return reserve(*args, **kwargs)

    def before_send(*args, **kwargs):
        pause()

    def after_receipt(*args, **kwargs):
        nonlocal arrivals
        result = dispatch(*args, **kwargs)
        with lock:
            arrivals += 1
            reached = arrivals == (2 if boundary == "team_receipts" else 1)
        if reached:
            pause()
        return result

    def before_report(store, rid, token, kind, **data):
        if kind == "complete" and "report" in data:
            pause()
        return advance(store, rid, token, kind, **data)

    with ExitStack() as stack:
        stack.enter_context(patch("quality.model_eval.API_URL", origin))
        stack.enter_context(
            patch("hybrid_worker.key", return_value="test-only-loopback")
        )
        if boundary == "before_reserve":
            stack.enter_context(
                patch("hybrid_worker.reserve_cost", side_effect=before_reserve)
            )
        elif boundary == "after_reserve":
            stack.enter_context(
                patch("hybrid_worker.provider", side_effect=before_send)
            )
        elif boundary in {"after_receipt", "team_receipts"}:
            stack.enter_context(
                patch("hybrid_worker.dispatch", side_effect=after_receipt)
            )
        elif boundary == "before_report":
            stack.enter_context(patch.object(Store, "advance", before_report))
        async with backend(location, postgres) as (store, _saver):
            if not await work_once(store, _saver):
                raise RuntimeError("The intended job was not queued")


if __name__ == "__main__":
    origin, boundary, marker = sys.argv[1:]
    postgres = os.environ.get("DII_CRASH_POSTGRES") == "1"
    asyncio.run(
        run(os.environ["DII_CRASH_DB"], postgres, origin, boundary, Path(marker)),
        loop_factory=asyncio.SelectorEventLoop,
    )
