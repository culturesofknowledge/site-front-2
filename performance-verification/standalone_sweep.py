#!/usr/bin/env python3
"""Every-page check of an EMLO deployment — standalone, stdlib only, no Mongo,
no browser. Same checks as pv/sweep.py; results go to a SQLite file.
Resumable: re-run the same command and it skips records already OK.

    python3 standalone_sweep.py --base https://emlo2.cottagelabs.com \
        --compare https://emlo.cottagelabs.com --auth user:pass --out sweep.sqlite
    # optional: --workers 4  --types person,location

Copy sweep.sqlite back and load it with:  python cli.py import-sweep sweep.sqlite
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import http.client
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TYPE_TO_CORE = {"repository": "institutions", "location": "locations", "person": "people",
                "work": "works", "image": "images", "manifestation": "manifestations",
                "comment": "comments", "resource": "resources"}
TRANSIENT = (urllib.error.URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException)


def get(base, path, headers, timeout=60, retries=3, data=None):
    req = urllib.request.Request(base.rstrip("/") + "/" + path, headers=headers, data=data)
    for attempt in range(1, retries + 2):
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(), round((time.time() - t0) * 1000), attempt, ""
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt > retries:
                return e.code, b"", round((time.time() - t0) * 1000), attempt, f"HTTP {e.code}"
        except TRANSIENT as e:
            if attempt > retries:
                return 0, b"", round((time.time() - t0) * 1000), attempt, str(e)[:200]
        time.sleep(2 ** attempt)


def uuids(base, headers, core, page=5000):
    start = 0
    while True:
        q = urllib.parse.urlencode({"q": "*:*", "fl": "uuid", "rows": page, "start": start,
                                    "sort": "uuid asc", "wt": "json"})
        st, body, *_ = get(base, f"solr/{core}/select?{q}", headers, timeout=180)
        if st != 200:
            raise SystemExit(f"cannot list {core}: HTTP {st}")
        r = json.loads(body)["response"]
        for d in r["docs"]:
            if d.get("uuid"):
                yield d["uuid"]
        start += page
        if not r["docs"] or start >= r["numFound"]:
            return


# index bookkeeping that legitimately differs between two indexes of the same data
VOLATILE = {"_version_", "timestamp_indexed", "ox_internalAdded"}


def _norm(doc):
    return {k: v for k, v in (doc or {}).items() if k not in VOLATILE}


def check(base, headers, ptype, uuid, cmp_base=None, cmp_headers=None):
    probs, row = [], {"id": f"{ptype}:{uuid}", "type": ptype, "uuid": uuid}
    b_primary = None
    st, body, ms, att, err = get(base, f"profile-data/{ptype}/{uuid}", headers)
    row.update(data_status=st, data_ms=ms, data_kb=round(len(body) / 1024, 1), data_attempts=att)
    if st != 200:
        probs.append(f"profile-data {err or st}")
    else:
        try:
            p = b_primary = json.loads(body).get("primary")
            if not p:
                probs.append("profile-data: primary record missing")
            elif p.get("uuid") != uuid:
                probs.append("profile-data: wrong record returned")
        except ValueError:
            probs.append("profile-data: invalid JSON")
    st, _, ms, att, err = get(base, f"profile/{ptype}/{uuid}", headers)
    row.update(page_status=st, page_ms=ms, page_attempts=att)
    if st != 200:
        probs.append(f"page {err or st}")

    # same record on the reference server (old code renders from /solr directly)
    row.update(a_page_status=None, a_page_ms=None, a_data_ms=None, a_exists=None, same=None, diff_fields="[]")
    if cmp_base:
        st, _, ms, _, err = get(cmp_base, f"profile/{ptype}/{uuid}", cmp_headers)
        row.update(a_page_status=st, a_page_ms=ms)
        q = urllib.parse.urlencode({"q": f'uuid:"{uuid}"', "rows": 1, "wt": "json"})
        st, body, ms, _, err = get(cmp_base, f"solr/{TYPE_TO_CORE[ptype]}/select?{q}", cmp_headers)
        row["a_data_ms"] = ms
        docs = json.loads(body)["response"]["docs"] if st == 200 else []
        row["a_exists"] = int(bool(docs))
        if docs and b_primary:
            a_doc, b_doc = _norm(docs[0]), _norm(b_primary)
            # fields the branch strips ON PURPOSE from /profile-data (views/solr.py):
            # uuid_related always; on repository, table fields emptied after use
            diff = sorted(k for k in set(a_doc) | set(b_doc)
                          if a_doc.get(k) != b_doc.get(k)
                          and k != "uuid_related"
                          and not (ptype == "repository" and b_doc.get(k) == []))
            row["same"] = int(not diff)
            row["diff_fields"] = json.dumps(diff)

    row["problems"] = json.dumps(probs)
    row["ok"] = int(not probs)
    row["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return row


COLS = ["id", "type", "uuid", "ok", "problems", "data_status", "data_ms", "data_kb", "data_attempts",
        "page_status", "page_ms", "page_attempts", "checked_at",
        "a_page_status", "a_page_ms", "a_data_ms", "a_exists", "same", "diff_fields"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="app URL, e.g. http://localhost:5000")
    ap.add_argument("--out", default="sweep.sqlite")
    ap.add_argument("--auth", default=None, help="user:pass for HTTP Basic auth, if needed")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--types", default=",".join(TYPE_TO_CORE))
    ap.add_argument("--compare", default=None, help="reference server to compare against, e.g. https://emlo.cottagelabs.com")
    a = ap.parse_args()

    headers = {"Accept": "*/*", "User-Agent": "emlo-sweep/1.0"}
    if a.auth:
        headers["Authorization"] = "Basic " + base64.b64encode(a.auth.encode()).decode()

    db = sqlite3.connect(a.out, check_same_thread=False)
    db.execute(f"CREATE TABLE IF NOT EXISTS results ({', '.join(c + ' PRIMARY KEY' if c == 'id' else c for c in COLS)})")
    db.execute("CREATE TABLE IF NOT EXISTS meta (type PRIMARY KEY, n_records)")
    lock = threading.Lock()

    for ptype in [t.strip() for t in a.types.split(",") if t.strip()]:
        done = {r[0] for r in db.execute("SELECT id FROM results WHERE type=? AND ok=1", (ptype,))}
        todo = [u for u in uuids(a.base, headers, TYPE_TO_CORE[ptype]) if f"{ptype}:{u}" not in done]
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (ptype, len(todo) + len(done)))
        db.commit()
        print(f"[{ptype}] {len(todo) + len(done)} records; {len(done)} already OK; checking {len(todo)}", flush=True)
        n = bad = 0
        t0 = time.time()
        with cf.ThreadPoolExecutor(a.workers) as ex:
            futs = [ex.submit(check, a.base, headers, ptype, u, a.compare, headers) for u in todo]
            for f in cf.as_completed(futs):
                try:
                    row = f.result()
                except Exception as e:  # never stop the sweep for one record
                    print("record error:", e, flush=True)
                    continue
                with lock:
                    db.execute(f"INSERT OR REPLACE INTO results VALUES ({','.join('?' * len(COLS))})",
                               [row[c] for c in COLS])
                    n += 1
                    bad += not row["ok"]
                    if n % 100 == 0:
                        db.commit()
                    if n % 1000 == 0 or n == len(todo):
                        print(f"[{ptype}] {n}/{len(todo)} problems={bad} {n / (time.time() - t0):.1f}/s", flush=True)
        db.commit()
    print("done", flush=True)


if __name__ == "__main__":
    main()
