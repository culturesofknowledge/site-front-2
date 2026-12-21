"""Live status for the dashboard: the newest pixel run (from Mongo) plus the
DigitalOcean all-records sweep (read over ssh every `interval` seconds)."""
from __future__ import annotations

import re
import subprocess
import threading
import time

from .db import db, now_utc

SSH_HOST = "emlo-2"
SWEEP_DIR = "/home/cloo/performance-verification"
TYPE_ORDER = ["repository", "location", "person", "work", "image",
              "manifestation", "comment", "resource"]
_LINE = re.compile(r"^\[(\w+)\] (\d+)/(\d+) problems=(\d+) ([\d.]+)/s")

_sweep: dict = {"checked_at": None, "reachable": None, "error": None}


def _fetch_sweep() -> dict:
    # last progress line per type (finished types scroll far up the log)
    per_type = "; ".join(f"grep '^\\[{t}\\]' sweep.log | tail -1" for t in TYPE_ORDER)
    cmd = (f"cd {SWEEP_DIR} && {{ {per_type}; }}; echo '---'; "
           f"tail -1 sweep.log; echo '---'; pgrep -c -f 'python3 standalone_sweep' || true")
    out = subprocess.run(["ssh", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes", SSH_HOST, cmd],
                         capture_output=True, text=True, timeout=60)
    if out.returncode not in (0, 1) or "---" not in out.stdout:
        return {"reachable": False, "error": (out.stderr or out.stdout).strip()[-300:]}
    lines, last, procs = out.stdout.split("---\n")[:3]
    types = {}
    for ln in lines.splitlines():
        m = _LINE.match(ln)
        if m:
            types[m[1]] = {"done": int(m[2]), "total": int(m[3]),
                           "problems": int(m[4]), "rate": float(m[5])}
    running = int(procs.strip() or 0) > 0
    last = last.strip()
    return {"reachable": True, "error": None, "running": running, "last_line": last,
            "finished": last == "done",
            "types": [{"type": t, **types[t]} if t in types else {"type": t}
                      for t in TYPE_ORDER],
            "problems": sum(v["problems"] for v in types.values())}


def _loop(interval: int):
    while True:
        try:
            res = _fetch_sweep()
        except Exception as exc:  # ssh timeout etc.
            res = {"reachable": False, "error": str(exc)[-300:]}
        res["checked_at"] = now_utc().isoformat(timespec="seconds")
        if res.get("reachable") is False:
            res.setdefault("unreachable_since", _sweep.get("unreachable_since") or res["checked_at"])
        _sweep.clear()
        _sweep.update(res)
        time.sleep(interval)


def start(interval: int = 120):
    threading.Thread(target=_loop, args=(interval,), name="pv-live-sweep", daemon=True).start()


def status() -> dict:
    r = db().runs.find_one({"profile": "pixel"}, sort=[("created_at", -1)])
    pixel = None
    if r:
        hb = r.get("last_heartbeat")
        pixel = {"id": str(r["_id"]), "status": r.get("status"),
                 "progress": r.get("progress", {}), "totals": r.get("totals", {}),
                 "workers": r.get("workers"),
                 "started_at": r.get("started_at").isoformat(timespec="seconds") if r.get("started_at") else None,
                 "heartbeat_age_s": int((now_utc() - hb).total_seconds()) if hb else None,
                 "error": r.get("error")}
    return {"now": now_utc().isoformat(timespec="seconds"), "pixel": pixel, "sweep": dict(_sweep)}
