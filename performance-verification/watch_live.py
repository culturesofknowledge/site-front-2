"""Silent watcher for the Live dashboard. Polls /api/live once a minute, prints
nothing while things are fine, and exits (with a sound + desktop notification)
only when something needs attention. Re-run it after handling the event."""
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

API = "http://127.0.0.1:8900/api/live"
SOUNDS = "/usr/share/sounds/freedesktop/stereo/"
PROBLEMS_LIMIT = 50
UNREACHABLE_MIN = 15
HEARTBEAT_MAX_S = 300
SWEEP_STALL_MIN = 30
ERROR_BURST = 30          # new pixel ERRORs within 10 min (e.g. hotspot DNS dropout)


def alert(msg, good=False):
    print(datetime.now().strftime("%H:%M"), msg, flush=True)
    subprocess.run(["notify-send", "EMLO release test", msg], check=False)
    subprocess.run(["paplay", SOUNDS + ("complete.oga" if good else "alarm-clock-elapsed.oga")], check=False)
    sys.exit(0)


def main():
    down_since, last_sweep, sweep_moved = None, None, time.time()
    err_hist = []             # (time, pixel ERROR total)
    last_tick = time.time()
    while True:
        if time.time() - last_tick > 300:   # laptop was asleep: don't count that as a stall
            sweep_moved, err_hist = time.time(), []
        last_tick = time.time()
        try:
            j = json.load(urllib.request.urlopen(API, timeout=20))
            down_since = None
        except Exception as exc:
            down_since = down_since or time.time()
            if time.time() - down_since > 180:
                alert(f"dashboard down >3 min: {exc}")
            time.sleep(60)
            continue
        p, s = j.get("pixel") or {}, j.get("sweep") or {}
        if p.get("status") in ("completed", "failed", "cancelled"):
            alert(f"pixel run {p['id']}: {p['status']} {p.get('progress')} {p.get('totals')} {p.get('error') or ''}",
                  good=p["status"] == "completed")
        if p.get("status") == "running" and (p.get("heartbeat_age_s") or 0) > HEARTBEAT_MAX_S:
            alert(f"pixel run {p['id']}: no heartbeat for {p['heartbeat_age_s']}s")
        errs = (p.get("totals") or {}).get("ERROR", 0)
        err_hist = [(t, n) for t, n in err_hist if time.time() - t < 600] + [(time.time(), errs)]
        if errs - err_hist[0][1] >= ERROR_BURST:
            alert(f"pixel run {p['id']}: {errs - err_hist[0][1]} new page errors in 10 min (network?)")
        if s and s.get("reachable") is False and s.get("unreachable_since"):
            since = datetime.fromisoformat(s["unreachable_since"])
            if (datetime.now(timezone.utc) - since).total_seconds() > UNREACHABLE_MIN * 60:
                alert(f"DigitalOcean unreachable since {s['unreachable_since']}: {s.get('error')}")
        if s.get("finished"):
            s = {}                          # sweep done (already reported): watch the pixel run only
        if s.get("reachable"):
            if s.get("finished"):
                alert(f"DO sweep finished, problems={s.get('problems')}", good=True)
            if not s.get("running"):
                alert(f"DO sweep NOT running (no 'done'): {s.get('last_line')}")
            if (s.get("problems") or 0) >= PROBLEMS_LIMIT:
                alert(f"DO sweep problems={s['problems']}: {s.get('last_line')}")
            if s.get("last_line") != last_sweep:
                last_sweep, sweep_moved = s.get("last_line"), time.time()
            elif time.time() - sweep_moved > SWEEP_STALL_MIN * 60:
                alert(f"DO sweep stalled {SWEEP_STALL_MIN} min at: {last_sweep}")
        time.sleep(60)


if __name__ == "__main__":
    main()
