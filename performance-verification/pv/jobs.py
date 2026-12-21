"""Background run queue. One dispatcher thread drains `queued` runs and executes
them (sequentially by default; `max_concurrent_runs` raises the limit)."""
from __future__ import annotations

import threading
import time
import traceback

from bson.objectid import ObjectId

from . import runner
from .db import DatabaseUnavailable, db, healthy, now_utc


class JobManager:
    def __init__(self, cfg):
        self.cfg = cfg
        self._dispatcher: threading.Thread | None = None
        self._stop = threading.Event()
        self._active: dict[str, threading.Event] = {}   # run_id -> cancel event
        self._lock = threading.Lock()

    # ── lifecycle ─────────────────────────────────────────────────────────
    def start(self):
        # Fail only runs that are genuinely stale (no heartbeat for >2 min) —
        # a live run started elsewhere (e.g. the CLI) keeps its heartbeat fresh.
        import datetime

        cutoff = now_utc() - datetime.timedelta(seconds=120)
        try:
            for r in db().runs.find({"status": {"$in": ["running", "starting"]}}):
                hb = r.get("last_heartbeat")
                if hb is None or hb < cutoff:
                    db().runs.update_one({"_id": r["_id"]}, {"$set": {
                        "status": "failed", "error": "process restarted / stale",
                        "finished_at": now_utc()}})
        except DatabaseUnavailable:
            pass
        self._dispatcher = threading.Thread(target=self._loop, name="pv-dispatcher", daemon=True)
        self._dispatcher.start()

    def shutdown(self):
        self._stop.set()
        with self._lock:
            for ev in self._active.values():
                ev.set()

    # ── public API ────────────────────────────────────────────────────────
    def enqueue(self, profile_name: str, note: str = "") -> ObjectId:
        self.cfg.profile(profile_name)  # validate
        doc = {
            "status": "queued",
            "profile": profile_name,
            "note": note,
            "created_at": now_utc(),
            "servers": {"a": self.cfg.server_a, "b": self.cfg.server_b},
            "throttle": {"a": self.cfg.server_a["throttle"], "b": self.cfg.server_b["throttle"]},
            "config_snapshot": self.cfg.public_snapshot(),
            "samples_per_case": int(self.cfg.profile(profile_name).get(
                "samples_per_case", self.cfg.samples_per_case)),
            "workers": self.cfg.workers,
            "progress": {"done": 0, "total": 0},
            "totals": {},
        }
        return db().runs.insert_one(doc).inserted_id

    def cancel(self, run_id) -> bool:
        rid = run_id if isinstance(run_id, ObjectId) else ObjectId(run_id)
        with self._lock:
            ev = self._active.get(str(rid))
        if ev:
            ev.set()
            return True
        res = db().runs.update_one(
            {"_id": rid, "status": "queued"},
            {"$set": {"status": "cancelled", "finished_at": now_utc()}},
        )
        return res.modified_count > 0

    def active_run_ids(self) -> list[str]:
        with self._lock:
            return list(self._active)

    # ── dispatcher loop ───────────────────────────────────────────────────
    def _loop(self):
        while not self._stop.is_set():
            try:
                if not healthy():
                    time.sleep(3)
                    continue
                with self._lock:
                    slots = self.cfg.max_concurrent_runs - len(self._active)
                if slots <= 0:
                    time.sleep(1)
                    continue
                doc = db().runs.find_one_and_update(
                    {"status": "queued"},
                    {"$set": {"status": "starting", "picked_at": now_utc()}},
                    sort=[("created_at", 1)],
                )
                if not doc:
                    time.sleep(1.5)
                    continue
                self._spawn(doc["_id"], doc["profile"])
            except DatabaseUnavailable:
                time.sleep(3)
            except Exception:
                traceback.print_exc()
                time.sleep(2)

    def _spawn(self, run_id, profile_name):
        cancel = threading.Event()
        with self._lock:
            self._active[str(run_id)] = cancel

        def _target():
            try:
                runner.execute_run(run_id, self.cfg, profile_name, cancel)
            except DatabaseUnavailable:
                pass
            except Exception:
                traceback.print_exc()
                try:
                    db().runs.update_one({"_id": run_id}, {"$set": {
                        "status": "failed", "finished_at": now_utc(),
                        "error": "unhandled exception; see server log"}})
                except Exception:
                    pass
            finally:
                with self._lock:
                    self._active.pop(str(run_id), None)

        threading.Thread(target=_target, name=f"pv-run-{run_id}", daemon=True).start()
