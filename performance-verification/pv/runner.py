"""Execute a verification run: select cases, load them on A and B, compare, persist."""
from __future__ import annotations

import queue as _queue
import random
import socket
import threading
import time
import traceback
import zlib

from bson import Binary
from bson.objectid import ObjectId

from . import compare, corpus_spec, fetch, fingerprint
from .browser import BrowserWorker
from .db import DatabaseUnavailable, db, healthy, now_utc

_IMPORTANT_TAGS = ["large", "minimal", "unicode", "organization",
                   "has-manifestation", "has-comment", "has-resource", "medium"]


# ── network guard ──────────────────────────────────────────────────────────
# On a flaky connection (phone hotspot) a DNS dropout makes every page fail in
# milliseconds, burning through thousands of cases as ERROR. Workers instead
# pause until both servers are reachable again, and redo a case that errored
# while the network was down.

def _network_ok(cfg) -> bool:
    from urllib.parse import urlparse
    try:
        for srv in (cfg.server_a, cfg.server_b):
            u = urlparse(srv["url"])
            socket.create_connection((u.hostname, u.port or 443), timeout=10).close()
        return True
    except OSError:
        return False


def _wait_for_network(cfg, cancel: threading.Event, log=print) -> bool:
    """Block until both servers are reachable. Returns True if it had to wait."""
    if _network_ok(cfg):
        return False
    log("network down — pausing until both servers are reachable")
    while not cancel.is_set() and not _network_ok(cfg):
        time.sleep(15)
    log("network back — resuming")
    return True


def _process_case_guarded(case, bw, cfg, run_id, samples, cancel, log=print):
    _wait_for_network(cfg, cancel, log)
    for _ in range(3):
        verdict = _process_case(case, bw, cfg, run_id, samples, cancel)
        if verdict != compare.ERROR or cancel.is_set():
            return verdict
        waited = _wait_for_network(cfg, cancel, log)
        net_fail = db().page_captures.count_documents(
            {"run_id": run_id, "case_id": case["_id"], "error": {"$regex": "net::ERR_"}})
        if not (waited or net_fail):
            return verdict
        if not waited:
            time.sleep(15)   # network blipped and came straight back
        db().comparisons.delete_many({"run_id": run_id, "case_id": case["_id"]})
        db().page_captures.delete_many({"run_id": run_id, "case_id": case["_id"]})
    return verdict


# ── case selection ─────────────────────────────────────────────────────────

def _sample_profiles(docs: list[dict], k: int, rng: random.Random) -> list[dict]:
    if len(docs) <= k:
        return docs
    by_tag: dict[str, dict] = {}
    for d in docs:
        for t in d.get("tags", []):
            if t in _IMPORTANT_TAGS:
                by_tag.setdefault(t, d)
    picked = list({d["_id"]: d for d in by_tag.values()}.values())
    picked_ids = {d["_id"] for d in picked}
    rest = [d for d in docs if d["_id"] not in picked_ids]
    rng.shuffle(rest)
    picked += rest[: max(0, k - len(picked))]
    return picked[:k]


def select_cases(cfg, profile_name: str) -> list[dict]:
    prof = cfg.profile(profile_name)
    letters = prof.get("browse_letters", "all")
    letter_set = None if letters == "all" else set(letters)
    matrix = str(prof.get("query_matrix", "full"))
    ppt = int(prof.get("profiles_per_type", 40))
    rng = random.Random(1234)

    cases: list[dict] = list(db().corpus.find({"kind": "static"}))

    for c in db().corpus.find({"kind": "browse"}):
        if letter_set is None or c.get("letter", "") in letter_set:
            cases.append(c)

    sq: dict = {"kind": "search"}
    if matrix == "core":
        sq["tags"] = "core"
    if matrix != "none":
        cases += list(db().corpus.find(sq))

    for t in corpus_spec.PROFILE_TYPES:
        docs = list(db().corpus.find({"kind": "profile", "type": t}))
        cases += _sample_profiles(docs, ppt, rng)

    return cases


# ── persistence ────────────────────────────────────────────────────────────

def _gz(text: str) -> Binary:
    return Binary(zlib.compress((text or "").encode("utf-8"), 6))


def _store_capture(run_id, case, cap: fetch.PageCapture, cfg, keep_screenshot: bool):
    fp, lines = fingerprint.fingerprint(cap.content_html, cfg.server_a, cfg.server_b,
                                        cfg.sibling_run_buckets)
    db().page_captures.insert_one({
        "run_id": run_id,
        "case_id": case["_id"],
        "server": cap.server,
        "ok": cap.ok,
        "error": cap.error,
        "status": cap.status,
        "final_url": cap.final_url,
        "redirected": cap.redirected,
        "title": cap.title,
        "dom_nodes": cap.dom_nodes,
        "content_ready": cap.content_ready,
        "console_errors": cap.console_errors,
        "js_page_errors": cap.js_page_errors,
        "request_count": cap.request_count,
        "request_bytes": cap.request_bytes,
        "api_calls": cap.api_calls,
        "timing": cap.timing_summary(),
        "fingerprint": fp,
        "fingerprint_lines": lines[:1500],
        "content_text_gz": _gz(cap.content_text[:200_000]),
        "content_html_gz": _gz(cap.content_html[:2_000_000]),
        "screenshot_b64": cap.screenshot_b64 if keep_screenshot else "",
        "screenshot_dropped": bool(cap.screenshot_b64 and not keep_screenshot),
        "created_at": now_utc(),
    })


# ── per-case work ──────────────────────────────────────────────────────────

def _process_case(case, bw: BrowserWorker, cfg, run_id, samples: int,
                  cancel: threading.Event) -> str | None:
    if cancel.is_set():
        return None
    ctx_a = ctx_b = None
    try:
        ctx_a = bw.context(cfg.server_a)
        ctx_b = bw.context(cfg.server_b)
        anchors = fetch.ANCHORS_BY_KIND.get(case["kind"], ["#content", "main", "body"])

        cap_a, cap_b = fetch.capture_pair(
            ctx_a, ctx_b, case["path"],
            samples=samples,
            timeout_s=cfg.page_timeout_s,
            settle_s=cfg.settle_wait_s,
            ready_timeout_s=cfg.content_ready_timeout_s,
            content_anchors=anchors,
            screenshot=(cfg.screenshots != "never"),
            ss_full_page=cfg.screenshot_full_page,
            ss_max_h=cfg.screenshot_max_height_px,
            ss_max_w=cfg.screenshot_max_width,
            ss_q=cfg.screenshot_jpeg_quality,
        )
        cmp = compare.compare(case, cap_a, cap_b, cfg)
        cmp["run_id"] = run_id

        # Storage policy: pixel-diff % is always kept; the images (A / B / diff)
        # only for non-PASS cases.
        diff_img = cmp.pop("_diff_image_b64", "")
        keep_images = cmp["verdict"] != compare.PASS
        cmp["diff_image_b64"] = diff_img if keep_images else ""

        cmp["created_at"] = now_utc()
        db().comparisons.insert_one(cmp)
        _store_capture(run_id, case, cap_a, cfg, keep_images)
        _store_capture(run_id, case, cap_b, cfg, keep_images)
        return cmp["verdict"]
    except DatabaseUnavailable:
        raise
    except Exception as exc:  # never let one bad page kill the run
        try:
            db().comparisons.insert_one({
                "run_id": run_id, "case_id": case["_id"], "kind": case["kind"],
                "path": case["path"], "verdict": compare.ERROR,
                "notes": [f"harness exception: {exc}"],
                "traceback": traceback.format_exc()[-4000:],
                "timing": [], "weight": [], "structural_diff": [], "content_diffs": [],
                "created_at": now_utc(),
            })
        except Exception:
            pass
        return compare.ERROR
    finally:
        for c in (ctx_a, ctx_b):
            if c:
                c.close()


# ── run orchestration ──────────────────────────────────────────────────────

def _heartbeat(run_id, stop: threading.Event):
    while not stop.wait(20):
        try:
            db().runs.update_one({"_id": run_id}, {"$set": {"last_heartbeat": now_utc()}})
        except Exception:
            pass


def execute_run(run_id: ObjectId, cfg, profile_name: str, cancel: threading.Event, log=print,
                cases: list[dict] | None = None):
    started = now_utc()
    db().runs.update_one({"_id": run_id}, {"$set": {
        "status": "running", "started_at": started, "last_heartbeat": started}})
    hb_stop = threading.Event()
    threading.Thread(target=_heartbeat, args=(run_id, hb_stop), daemon=True).start()
    log(f"run {run_id}: selecting cases for profile '{profile_name}'")

    prof = cfg.profile(profile_name)
    samples = int(prof.get("samples_per_case", cfg.samples_per_case))

    try:
        if cases is None:
            cases = select_cases(cfg, profile_name)
    except Exception as exc:
        db().runs.update_one({"_id": run_id}, {"$set": {
            "status": "failed", "finished_at": now_utc(),
            "error": f"case selection failed: {exc}"}})
        return

    totals = {k: 0 for k in ("PASS", "DATA_ONLY", "SUSPICIOUS", "ONE_SIDED", "LAYOUT_DIFF", "ERROR")}
    db().runs.update_one({"_id": run_id}, {"$set": {
        "progress": {"done": 0, "total": len(cases)},
        "totals": totals,
        "by_kind_total": _count_kinds(cases),
    }})
    log(f"run {run_id}: {len(cases)} cases, {cfg.workers} workers")

    case_q: _queue.Queue = _queue.Queue()
    for c in cases:
        case_q.put(c)
    result_q: _queue.Queue = _queue.Queue()
    fatal = threading.Event()  # DB went away

    def _worker():
        # Each worker thread owns its own Playwright + Chromium for its lifetime.
        try:
            with BrowserWorker() as bw:
                while not cancel.is_set():
                    try:
                        case = case_q.get_nowait()
                    except _queue.Empty:
                        return
                    try:
                        verdict = _process_case_guarded(case, bw, cfg, run_id, samples, cancel, log)
                    except DatabaseUnavailable:
                        fatal.set()
                        cancel.set()
                        verdict = None
                    result_q.put(verdict)
        except Exception:
            traceback.print_exc()

    threads = [threading.Thread(target=_worker, name=f"pv-{run_id}-w{i}", daemon=True)
               for i in range(cfg.workers)]
    for t in threads:
        t.start()

    done = 0
    while done < len(cases) and any(t.is_alive() for t in threads):
        try:
            verdict = result_q.get(timeout=1.0)
        except _queue.Empty:
            continue
        done += 1
        if verdict in totals:
            totals[verdict] += 1
        if done % 3 == 0 or done == len(cases):
            try:
                db().runs.update_one({"_id": run_id}, {"$set": {
                    "progress.done": done, "totals": totals}})
            except DatabaseUnavailable:
                fatal.set()
                cancel.set()
    # drain any stragglers already queued
    while not result_q.empty():
        v = result_q.get()
        done += 1
        if v in totals:
            totals[v] += 1

    for t in threads:
        t.join(timeout=30)
    hb_stop.set()

    finished = now_utc()
    status = "failed" if fatal.is_set() else "cancelled" if cancel.is_set() else "completed"
    err = "database unreachable during run" if fatal.is_set() else None
    if healthy() and not fatal.is_set():
        try:  # list-page layout diffs that are only a data difference
            from . import recheck
            recheck.recheck_run(cfg, run_id, log=log)
        except Exception:
            traceback.print_exc()
    summary = _summarize(run_id) if healthy() else {}
    try:
        db().runs.update_one({"_id": run_id}, {"$set": {
            "status": status, "finished_at": finished,
            "duration_s": round((finished - started).total_seconds(), 1),
            "progress.done": done, "totals": totals, "error": err, "summary": summary,
        }})
    except DatabaseUnavailable:
        pass
    log(f"run {run_id}: {status}  {totals}")


def _count_kinds(cases: list[dict]) -> dict:
    out: dict = {}
    for c in cases:
        out[c["kind"]] = out.get(c["kind"], 0) + 1
    return out


def _summarize(run_id) -> dict:
    comps = list(db().comparisons.find({"run_id": run_id}))

    def _agg(metric_kind: str):
        rows: dict = {}
        for c in comps:
            for r in c.get(metric_kind, []):
                d = rows.setdefault(r["metric"], {"deltas": [], "pcts": []})
                d["deltas"].append(r["delta"])
                d["pcts"].append(r["pct"])
        out = {}
        for m, d in rows.items():
            ds = sorted(d["deltas"])
            ps = sorted(d["pcts"])
            if ds:
                out[m] = {"median_delta": ds[len(ds) // 2],
                          "median_pct": ps[len(ps) // 2], "n": len(ds)}
        return out

    return {
        "cases": len(comps),
        "verdicts": {v: sum(1 for c in comps if c.get("verdict") == v)
                     for v in ("PASS", "DATA_ONLY", "SUSPICIOUS", "ONE_SIDED", "LAYOUT_DIFF", "ERROR")},
        "timing_regressions": sum(1 for c in comps if c.get("timing_regressed")),
        "timing_improvements": sum(1 for c in comps if c.get("timing_improved")),
        "timing_agg": _agg("timing"),
        "weight_agg": _agg("weight"),
    }


# ── retry a finished run's ERROR cases in place ────────────────────────────

def retry_errors(run_id: ObjectId, cfg, *, passes: int = 3, log=print) -> dict:
    """Re-process every ERROR case of a finished run (e.g. pages that never loaded
    because the harness host lost DNS), replacing their results in place, then
    recount totals + summary. Repeats while errors remain, up to `passes`."""
    run = db().runs.find_one({"_id": run_id})
    samples = int(cfg.profile(run["profile"]).get("samples_per_case", cfg.samples_per_case))
    history = []
    for p in range(1, passes + 1):
        errs = list(db().comparisons.find({"run_id": run_id, "verdict": compare.ERROR}, {"case_id": 1}))
        if not errs:
            break
        ids = [e["case_id"] for e in errs]
        cases = list(db().corpus.find({"_id": {"$in": ids}}))
        db().comparisons.delete_many({"run_id": run_id, "case_id": {"$in": ids}})
        db().page_captures.delete_many({"run_id": run_id, "case_id": {"$in": ids}})
        log(f"retry pass {p}: {len(cases)} ERROR cases")

        case_q: _queue.Queue = _queue.Queue()
        for c in cases:
            case_q.put(c)
        cancel = threading.Event()

        def _worker():
            with BrowserWorker() as bw:
                while True:
                    try:
                        case = case_q.get_nowait()
                    except _queue.Empty:
                        return
                    _process_case(case, bw, cfg, run_id, samples, cancel)

        threads = [threading.Thread(target=_worker, daemon=True) for _ in range(cfg.workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        left = db().comparisons.count_documents({"run_id": run_id, "verdict": compare.ERROR})
        history.append({"pass": p, "retried": len(cases), "still_error": left, "at": now_utc()})
        log(f"retry pass {p}: {left} still ERROR")

    totals = {k: db().comparisons.count_documents({"run_id": run_id, "verdict": k})
              for k in ("PASS", "DATA_ONLY", "SUSPICIOUS", "ONE_SIDED", "LAYOUT_DIFF", "ERROR")}
    db().runs.update_one({"_id": run_id}, {"$set": {"totals": totals, "summary": _summarize(run_id)},
                                           "$push": {"retries": {"$each": history}}})
    return totals
