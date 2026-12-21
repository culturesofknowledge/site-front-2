"""MongoDB access. Collections, indexes, health check.

Collections
-----------
corpus       one doc per test case            {_id, kind, path, ...}
runs         one doc per verification run     {_id, status, progress, totals, ...}
page_captures  one doc per (run, case, server) {run_id, case_id, server, timing, ...}
comparisons  one doc per (run, case)          {run_id, case_id, verdict, diffs, ...}
"""
from __future__ import annotations

import threading
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError

_client: MongoClient | None = None
_db = None
_lock = threading.Lock()


class DatabaseUnavailable(RuntimeError):
    pass


def init(uri: str, db_name: str, *, timeout_ms: int = 4000):
    """Connect and verify. Raises DatabaseUnavailable if the server can't be pinged."""
    global _client, _db
    with _lock:
        try:
            client = MongoClient(uri, serverSelectionTimeoutMS=timeout_ms, tz_aware=True)
            client.admin.command("ping")
        except PyMongoError as exc:
            raise DatabaseUnavailable(f"cannot reach MongoDB at {uri}: {exc}") from exc
        _client = client
        _db = client[db_name]
        _ensure_indexes()
    return _db


def db():
    if _db is None:
        raise DatabaseUnavailable("db.init() has not been called")
    return _db


def healthy() -> bool:
    try:
        if _client is None:
            return False
        _client.admin.command("ping")
        return True
    except PyMongoError:
        return False


def _ensure_indexes():
    _db.corpus.create_index([("kind", ASCENDING)])
    _db.corpus.create_index([("type", ASCENDING)])
    _db.corpus.create_index([("tags", ASCENDING)])
    _db.corpus.create_index([("path", ASCENDING)], unique=True)
    _db.runs.create_index([("status", ASCENDING)])
    _db.runs.create_index([("created_at", DESCENDING)])
    _db.page_captures.create_index(
        [("run_id", ASCENDING), ("case_id", ASCENDING), ("server", ASCENDING)]
    )
    _db.comparisons.create_index([("run_id", ASCENDING), ("case_id", ASCENDING)], unique=True)
    _db.comparisons.create_index([("run_id", ASCENDING), ("verdict", ASCENDING)])


# ── small helpers used across the codebase ──────────────────────────────────

def now_utc():
    import datetime

    return datetime.datetime.now(datetime.timezone.utc)


def as_public(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """Stringify _id / ObjectId-ish fields so Flask can jsonify a doc."""
    if doc is None:
        return None
    out = dict(doc)
    if "_id" in out:
        out["_id"] = str(out["_id"])
    for k in ("run_id", "case_id"):
        if k in out and not isinstance(out[k], str):
            out[k] = str(out[k])
    return out
