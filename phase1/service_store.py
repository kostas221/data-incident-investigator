"""Short transactions. Only the current lease holder may advance a running job."""
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Condition, Event, RLock, Thread, local
from uuid import uuid4

import psycopg
from psycopg_pool import ConnectionPool

TERMINAL = {"complete", "partial", "abstained", "cancelled", "failed", "ready_for_review", "rejected",
            "approved", "stale", "publishing", "published"}
LEASE = 15
ATTEMPTS = 3


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


class LostLease(Exception):
    pass


def now():
    return datetime.now(UTC).isoformat()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(obj):
    return sha256(encode(obj).encode()).hexdigest()


class _PoolClosable:
    """Thin compatibility shim so existing callers can invoke `store.db.close()`."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def close(self) -> None:
        self._pool.close()


class Store:
    def __init__(self, location, postgres=False):
        self.pg = postgres
        self.location = location
        self.lock = RLock()
        self._local = local()
        self._cond = Condition()
        self._event_seq = 0
        self._pool: ConnectionPool | None = None
        if postgres:
            self._pool = ConnectionPool(
                location,
                check=ConnectionPool.check_connection,
                min_size=1,
                max_size=8,
                open=True,
                kwargs={"autocommit": True},
            )
            self.db = _PoolClosable(self._pool)
        else:
            self.db = sqlite3.connect(location, isolation_level=None, check_same_thread=False, timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
        with self.transaction():
            if postgres:
                self.sql("SELECT pg_advisory_xact_lock(917305)")
            self.sql("CREATE TABLE IF NOT EXISTS dii_migrations(version INTEGER PRIMARY KEY)")
            versions = {row[0] for row in self.sql("SELECT version FROM dii_migrations")}
            for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
                version = int(path.name.split("_")[0])
                if version not in versions:
                    for command in path.read_text().split(";"):
                        if command.strip():
                            self.sql(command)
                    self.sql("INSERT INTO dii_migrations VALUES (?)", version)
                    if version == 2:
                        for rid, body in self.sql("SELECT id,body FROM dii_runs").fetchall():
                            self.sql("UPDATE dii_runs SET created_at=? WHERE id=?", json.loads(body)["created_at"], rid)
                    elif version == 3:
                        self.sql("UPDATE dii_requests SET created_at=? WHERE created_at IS NULL", time.time())

        self._stop = Event()
        if self.pg:
            self._ready = Event()
            self._listener = Thread(target=self._listen, daemon=True)
            self._listener.start()
            self._ready.wait(2)

    def _listen(self):
        # Dedicated session. Event rows remain authoritative during reconnects.
        while not self._stop.is_set():
            try:
                with psycopg.connect(self.location, autocommit=True, connect_timeout=3) as conn:
                    conn.execute("LISTEN dii_events")
                    self._ready.set()
                    self._notify_local()
                    while not self._stop.is_set():
                        for _ in conn.notifies(timeout=0.25, stop_after=1):
                            self._notify_local()
            except psycopg.Error:
                self._stop.wait(1)

    def close(self) -> None:
        self._stop.set()
        if self.pg:
            self._listener.join(timeout=4)
        self.db.close()

    def _notify_local(self) -> None:
        with self._cond:
            self._event_seq += 1
            self._cond.notify_all()

    def event_token(self) -> int:
        with self._cond:
            return self._event_seq

    def wait_for_event(self, seen_token: int, timeout: float = 1.0) -> int:
        """Wait for a new local event notification (instant wakeup) or timeout."""
        with self._cond:
            if self._event_seq == seen_token:
                self._cond.wait(timeout=timeout)
            return self._event_seq

    def sql(self, stmt, *args):
        conn = getattr(self._local, "conn", None) if self.pg else self.db
        if self.pg:
            if conn is None:
                assert self._pool is not None
                with self._pool.connection() as temp_conn:
                    return temp_conn.execute(stmt.replace("?", "%s"), args)
            return conn.execute(stmt.replace("?", "%s"), args)
        return self.db.execute(stmt, args)

    @contextmanager
    def transaction(self, write=True):
        if self.pg:
            assert self._pool is not None
            depth = getattr(self._local, "tx_depth", 0)
            if depth > 0:
                self._local.tx_depth = depth + 1
                try:
                    yield
                finally:
                    self._local.tx_depth = depth
                return
            with self._pool.connection() as conn:
                self._local.conn = conn
                self._local.tx_depth = 1
                self._local.dirty_events = False
                conn.execute("BEGIN")
                try:
                    yield
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                finally:
                    dirty = getattr(self._local, "dirty_events", False)
                    self._local.conn = None
                    self._local.tx_depth = 0
                    self._local.dirty_events = False
                if dirty:
                    self._notify_local()
            return

        with self.lock:
            self._local.dirty_events = False
            self.db.execute("BEGIN" if not write else "BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            finally:
                dirty = getattr(self._local, "dirty_events", False)
                self._local.dirty_events = False
            if dirty:
                self._notify_local()

    def request(self, key, signature, action):
        with self.transaction():
            inserted = self.sql(
                "INSERT INTO dii_requests(request_key,signature,response,created_at) VALUES (?,?,NULL,?) "
                "ON CONFLICT DO NOTHING",
                key, signature, time.time(),
            ).rowcount
            if not inserted:
                old, response = self.sql("SELECT signature,response FROM dii_requests WHERE request_key=?", key).fetchone()
                if signature != old:
                    raise Conflict("Idempotency key already used for a different request")
                return json.loads(response)
            response = action()
            self.sql("UPDATE dii_requests SET response=? WHERE request_key=?", encode(response), key)
            return response

    def prune_requests(self, max_age_seconds: float = 7 * 86_400) -> int:
        """Delete completed idempotency records older than `max_age_seconds`.

        Never removes in-flight rows (`response IS NULL`).
        """
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds must be non-negative")
        cutoff = time.time() - max_age_seconds
        with self.transaction():
            return self.sql(
                "DELETE FROM dii_requests WHERE response IS NOT NULL AND created_at IS NOT NULL AND created_at < ?",
                cutoff,
            ).rowcount

    def incident(self, body):
        ident = uuid4().hex
        self.sql("INSERT INTO dii_incidents VALUES (?,?)", ident, encode(body))
        return {"incident_id": ident}

    def enqueue(self, incident_id, options, parent=None, kind="run"):
        row = self.sql("SELECT body FROM dii_incidents WHERE id=?", incident_id).fetchone()
        if not row:
            raise Missing
        rid = uuid4().hex
        item = {"id": rid, "incident_id": incident_id, "incident": json.loads(row[0]), "kind": kind,
                    "parent_run_id": parent, "options": options, "state": "queued", "version": 0, "created_at": now()}
        self.sql("INSERT INTO dii_runs(id,incident_id,state,version,body,created_at) VALUES (?,?,?,0,?,?)",
                 rid, incident_id, "queued", encode(item), item["created_at"])
        self.sql("INSERT INTO dii_jobs(run_id,available) VALUES (?,?)", rid, time.time())
        self.event(item, "queued")
        name = "proposal" if kind == "proposal" else "run"
        return {name + "_id": rid, "url": f"/v1/{name}s/{rid}"}

    def load(self, rid, lock=False):
        suffix = " FOR UPDATE" if self.pg and lock else ""
        row = self.sql("SELECT body FROM dii_runs WHERE id=?" + suffix, rid).fetchone()
        if not row:
            raise Missing
        return json.loads(row[0])

    def read(self, rid):
        with self.transaction(False):
            return self.load(rid)

    def history(self, limit, offset):
        with self.transaction(False):
            rows = self.sql("SELECT body FROM dii_runs ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                            limit, offset)
            fields = ("id", "kind", "incident", "state", "parent_run_id", "options", "created_at",
                      "started_at", "finished_at", "decision")
            return [{k: item[k] for k in fields if k in item} for item in (json.loads(row[0]) for row in rows)]

    def event(self, item, kind, role="system", **payload):
        version = item["version"]
        item["version"] += 1
        rid = item["id"]
        changed = self.sql("UPDATE dii_runs SET version=?,state=?,body=?,created_at=? WHERE id=? AND version=?",
                           version + 1, item["state"], encode(item), item["created_at"], rid, version).rowcount
        if changed != 1:
            raise LostLease
        event = {"run_id": rid, "sequence": version + 1, "role": role, "kind": kind, "occurred_at": now(),
                     "correlation_id": rid, "payload": payload}
        self.sql("INSERT INTO dii_events VALUES (?,?,?)", rid, version + 1, encode(event))
        if self.pg:
            self.sql("SELECT pg_notify('dii_events', ?)", rid)
        self._local.dirty_events = True

    def events(self, rid, after):
        with self.transaction(False):
            item = self.load(rid)
            rows = self.sql("SELECT body FROM dii_events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 100",
                            rid, after)
            return [json.loads(row[0]) for row in rows], item["state"] in TERMINAL, item["version"]

    def claim(self):
        with self.transaction():
            stamp = time.time()
            row = self.sql("SELECT run_id,attempts FROM dii_jobs WHERE available<=? ORDER BY available LIMIT 1"
                           + (" FOR UPDATE SKIP LOCKED" if self.pg else ""), stamp).fetchone()
            if not row:
                return None
            rid, attempts = row
            item = self.load(rid, True)
            if attempts >= ATTEMPTS:
                self.finish(item, "failed", error="attempt_limit")
                return None
            token = uuid4().hex
            self.sql("UPDATE dii_jobs SET available=?, token=?, attempts=attempts+1 WHERE run_id=?",
                     stamp + LEASE, token, rid)
            item.setdefault("started_at", now())
            item.update(state="running", attempt=attempts + 1)
            self.event(item, "resumed" if attempts else "running", attempt=attempts + 1)
            return item, token

    def owned(self, rid, token):
        row = self.sql("SELECT token,available FROM dii_jobs WHERE run_id=?" +
                       (" FOR UPDATE" if self.pg else ""), rid).fetchone()
        if not row or row[0] != token or row[1] <= time.time():
            raise LostLease

    def beat(self, rid, token):
        with self.transaction():
            self.owned(rid, token)
            self.sql("UPDATE dii_jobs SET available=? WHERE run_id=?", time.time() + LEASE, rid)

    def advance(self, rid, token, kind, **data):
        with self.transaction():
            self.owned(rid, token)
            item = self.load(rid, True)
            if kind in TERMINAL:
                self.finish(item, kind, **data)
            else:
                self.event(item, kind, **data)

    def finish(self, item, state, **data):
        self.sql("DELETE FROM dii_jobs WHERE run_id=?", item["id"])
        item.update(state=state, finished_at=now(), **data)
        self.event(item, state)

    def cancel(self, rid):
        self.sql("DELETE FROM dii_jobs WHERE run_id=?", rid)
        item = self.load(rid, True)
        if item["state"] not in TERMINAL:
            self.finish(item, "cancelled")
        return {"state": item["state"]}
