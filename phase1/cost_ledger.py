"""Durable provider spending in integer micro-USD."""

import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from service_store import Conflict, Store, encode


class BudgetExceeded(ValueError):
    pass


def micro_usd(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 10**12:
        raise ValueError("Invalid micro-USD amount")
    return value


@dataclass(frozen=True)
class BudgetLimits:
    project: int
    day: int
    campaign: int

    @classmethod
    def configured(cls):
        return cls(
            *(
                micro_usd(int(os.environ.get(name, default)))
                for name, default in (
                    ("DII_COST_PROJECT_LIMIT", "5000000"),
                    ("DII_COST_DAILY_LIMIT", "500000"),
                    ("DII_COST_CAMPAIGN_LIMIT", "1000000"),
                )
            )
        )


def campaign_name(default):
    value = os.environ.get("DII_COST_CAMPAIGN", default)
    if not value.strip() or len(value) > 160:
        raise ValueError("Invalid cost campaign")
    return value


def buckets(project, day, campaign):
    # All writers acquire the three rows in the same order.
    return (
        ("project", project),
        ("project_day", encode([project, day])),
        ("campaign", campaign),
    )


def reserve_cost(
    store, reservation, project, campaign, amount, *, limits=None, at=None
):
    """Reserve inside a caller-owned write transaction. Roll back on any error."""
    micro_usd(amount, minimum=1)
    limits = limits if limits is not None else BudgetLimits.configured()
    day = (at or datetime.now(UTC)).astimezone(UTC).date().isoformat()
    inserted = store.sql(
        "INSERT INTO dii_cost_reservations(id,project_id,utc_day,campaign,reserved) "
        "VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
        reservation,
        project,
        day,
        campaign,
        amount,
    ).rowcount
    if not inserted:
        raise Conflict("Provider reservation already exists")
    for (scope, bucket), limit in zip(
        buckets(project, day, campaign),
        (limits.project, limits.day, limits.campaign),
        strict=True,
    ):
        micro_usd(limit)
        store.sql(
            "INSERT INTO dii_cost_buckets(scope,bucket,budget) VALUES (?,?,?) ON CONFLICT DO NOTHING",
            scope,
            bucket,
            limit,
        )
        changed = store.sql(
            "UPDATE dii_cost_buckets SET used=used+? WHERE scope=? AND bucket=? "
            "AND used<=budget-? AND used<=?-?",
            amount,
            scope,
            bucket,
            amount,
            limit,
            amount,
        ).rowcount
        if not changed:
            raise BudgetExceeded(f"{scope} budget exhausted")


def settle_cost(store, reservation, actual):
    """Settle once inside the transaction that persists the provider receipt."""
    micro_usd(actual)
    row = store.sql(
        "UPDATE dii_cost_reservations SET actual=? WHERE id=? AND actual IS NULL "
        "RETURNING project_id,utc_day,campaign,reserved",
        actual,
        reservation,
    ).fetchone()
    if row is None:
        previous = store.sql(
            "SELECT actual FROM dii_cost_reservations WHERE id=?", reservation
        ).fetchone()
        if previous != (actual,):
            raise Conflict("Missing reservation or conflicting settlement")
        return
    project, day, campaign, reserved = row
    for scope, bucket in buckets(project, day, campaign):
        store.sql(
            "UPDATE dii_cost_buckets SET used=used+? WHERE scope=? AND bucket=?",
            actual - reserved,
            scope,
            bucket,
        )


class EvaluationCosts:
    """Per-project provider accounting for a standalone evaluation runner."""

    def __init__(self, store, project, campaign):
        self.store, self.project, self.campaign = store, project, campaign

    def reserve(self, amount):
        reservation = "eval/" + uuid4().hex
        with self.store.transaction():
            reserve_cost(self.store, reservation, self.project, self.campaign, amount)
        return reservation

    def settle(self, reservation, actual):
        with self.store.transaction():
            settle_cost(self.store, reservation, actual)


@contextmanager
def evaluation_store():
    dsn = os.getenv("DII_DATABASE_URL")
    path = Path(
        os.getenv("DII_COST_SQLITE", str(Path(__file__).parent / "runs/service.sqlite"))
    )
    if not dsn:
        path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(dsn or path.resolve(), postgres=bool(dsn))
    try:
        yield store
    finally:
        store.close()
