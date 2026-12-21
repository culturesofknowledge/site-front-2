"""Every-page sweep: check EVERY profile record of the given types on the candidate
(server B) — not a sample. Lightweight (no browser): per record it fetches the
page shell and the single /profile-data call the page renders from, and checks
status, JSON validity, that the right record came back, size and time.

Results go to `sweep_results` (one doc per type:uuid), so a sweep is resumable:
re-running skips records already checked OK. Transient connection drops are
retried with backoff and recorded as `attempts`, so flakiness is visible but
isn't counted as a broken page.
"""
from __future__ import annotations

import concurrent.futures as cf
import http.client
import json
import time
import urllib.error
import urllib.request

from . import solr
from .db import db, now_utc

_TRANSIENT = (urllib.error.URLError, ConnectionError, TimeoutError, OSError,
              http.client.HTTPException)  # incl. IncompleteRead / RemoteDisconnected


def _uuids(server: dict, core: str, page: int = 5000):
    """Every uuid in a core. start/rows paging sorted by uuid — the app's /solr
    proxy rejects cursorMark, and the index doesn't change during a sweep."""
    start = 0
    while True:
        r = solr.select(server, core, {"q": "*:*", "fl": "uuid", "rows": page,
                                       "start": start, "sort": "uuid asc"}, timeout=180)
        docs = r.get("response", {}).get("docs", [])
        for d in docs:
            if d.get("uuid"):
                yield d["uuid"]
        start += page
        if not docs or start >= r.get("response", {}).get("numFound", 0):
            return


def _get(server: dict, path: str, timeout: float, retries: int):
    url = server["url"].rstrip("/") + "/" + path
    req = urllib.request.Request(url, headers=solr._headers(server) | {"Accept": "*/*"})
    attempt = 0
    while True:
        attempt += 1
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                return resp.status, body, round((time.time() - t0) * 1000), attempt, ""
        except urllib.error.HTTPError as exc:
            if exc.code >= 500 and attempt <= retries:
                time.sleep(2 ** attempt)
                continue
            return exc.code, b"", round((time.time() - t0) * 1000), attempt, f"HTTP {exc.code}"
        except _TRANSIENT as exc:
            if attempt <= retries:
                time.sleep(2 ** attempt)
                continue
            return 0, b"", round((time.time() - t0) * 1000), attempt, str(exc)[:200]


def _linked_uuids(primary: dict) -> int:
    """How many other records the primary links to (its uri-valued fields)."""
    n = 0
    for v in primary.values():
        for x in (v if isinstance(v, list) else [v]):
            if isinstance(x, str) and x.startswith("http://localhost/"):
                n += 1
    return n


def check_one(server: dict, ptype: str, uuid: str, *, timeout: float, retries: int) -> dict:
    try:
        return _check_one(server, ptype, uuid, timeout=timeout, retries=retries)
    except Exception as exc:  # one bad record must never stop a 1M-record sweep
        return {"_id": f"{ptype}:{uuid}", "type": ptype, "uuid": uuid, "checked_at": now_utc(),
                "problems": [f"harness exception: {exc!r}"[:300]], "ok": False}


def _check_one(server: dict, ptype: str, uuid: str, *, timeout: float, retries: int) -> dict:
    out = {"_id": f"{ptype}:{uuid}", "type": ptype, "uuid": uuid, "checked_at": now_utc(),
           "problems": []}

    st, body, ms, att, err = _get(server, f"profile-data/{ptype}/{uuid}", timeout, retries)
    out.update(data_status=st, data_ms=ms, data_kb=round(len(body) / 1024, 1),
               data_attempts=att)
    if st != 200:
        out["problems"].append(f"profile-data {err or st}")
    else:
        try:
            d = json.loads(body)
            primary = d.get("primary")
            if not primary:
                out["problems"].append("profile-data: primary record missing")
            elif primary.get("uuid") != uuid:
                out["problems"].append("profile-data: wrong record returned")
            else:
                out["n_links"] = _linked_uuids(primary)
            out["n_relations"] = len(d.get("relations") or [])
            out["n_table"] = sum(len(v or []) for v in (d.get("tableData") or {}).values())
        except ValueError:
            out["problems"].append("profile-data: invalid JSON")

    st, body, ms, att, err = _get(server, f"profile/{ptype}/{uuid}", timeout, retries)
    out.update(page_status=st, page_ms=ms, page_attempts=att)
    if st != 200:
        out["problems"].append(f"page {err or st}")

    out["ok"] = not out["problems"]
    return out


def sweep(cfg, types: list[str], *, workers: int = 8, timeout: float = 60.0,
          retries: int = 3, limit: int | None = None, log=print) -> dict:
    server = cfg.server_b
    col = db().sweep_results
    totals = {}
    for ptype in types:
        core = solr.TYPE_TO_CORE[ptype]
        done = {d["_id"] for d in col.find({"type": ptype, "ok": True}, {"_id": 1})}
        todo = [u for u in _uuids(server, core) if f"{ptype}:{u}" not in done]
        n_all = len(todo) + len(done)
        if limit:
            todo = todo[:limit]
        log(f"[{ptype}] {n_all} records on B; {len(done)} already OK; checking {len(todo)}")
        db().sweep_meta.update_one({"_id": ptype}, {"$set": {"n_records": n_all,
                                                             "updated_at": now_utc()}}, upsert=True)
        n = bad = 0
        t0 = time.time()
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = [ex.submit(check_one, server, ptype, u, timeout=timeout, retries=retries)
                    for u in todo]
            for f in cf.as_completed(futs):
                r = f.result()
                col.replace_one({"_id": r["_id"]}, r, upsert=True)
                n += 1
                bad += not r["ok"]
                if n % 1000 == 0 or n == len(todo):
                    rate = n / max(1e-6, time.time() - t0)
                    log(f"[{ptype}] {n}/{len(todo)}  problems={bad}  {rate:.1f}/s")
        totals[ptype] = {"checked": n, "problems": bad}
    return totals


def summary() -> dict:
    """Per-type results of every sweep so far (for the report)."""
    meta = {m["_id"]: m for m in db().sweep_meta.find()}
    out = {}
    for ptype, m in meta.items():
        q = {"type": ptype}
        docs = list(db().sweep_results.find(q, {"ok": 1, "data_ms": 1, "data_kb": 1,
                                                 "data_attempts": 1, "page_attempts": 1,
                                                 "page_ms": 1, "a_page_ms": 1, "a_data_ms": 1,
                                                 "a_exists": 1, "same": 1}))
        cmp_docs = [d for d in docs if d.get("a_exists") is not None]

        def avg(xs):
            xs = [x for x in xs if x is not None]
            return round(sum(xs) / len(xs)) if xs else None
        ms = sorted(d.get("data_ms", 0) for d in docs)
        kb = sorted(d.get("data_kb", 0) for d in docs)

        def pct(xs, p):
            return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None
        out[ptype] = {
            "n_records": m.get("n_records", 0), "checked": len(docs),
            "ok": sum(1 for d in docs if d.get("ok")),
            "retried": sum(1 for d in docs if d.get("data_attempts", 1) > 1
                           or d.get("page_attempts", 1) > 1),
            "ms_p50": pct(ms, .5), "ms_p95": pct(ms, .95), "ms_max": ms[-1] if ms else None,
            "kb_p50": pct(kb, .5), "kb_max": kb[-1] if kb else None,
            # vs the reference server (standalone_sweep.py --compare)
            "compared": len(cmp_docs),
            "identical": sum(1 for d in cmp_docs if d.get("same") == 1),
            "differ": sum(1 for d in cmp_docs if d.get("same") == 0),
            "only_b": sum(1 for d in cmp_docs if d.get("a_exists") == 0),
            "avg_ms_b": avg([(d.get("page_ms") or 0) + (d.get("data_ms") or 0) for d in cmp_docs]),
            "avg_ms_a": avg([(d.get("a_page_ms") or 0) + (d.get("a_data_ms") or 0) for d in cmp_docs]),
            "problems": [{"uuid": d["uuid"], "problems": d["problems"]}
                         for d in db().sweep_results.find({**q, "ok": False},
                                                          {"uuid": 1, "problems": 1}).limit(200)],
        }
    return out
