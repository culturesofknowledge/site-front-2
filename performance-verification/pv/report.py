"""Query helpers for the web UI + the whole-run HTML export."""
from __future__ import annotations

import zlib

from bson.objectid import ObjectId

from .db import as_public, db
from .glossary import VERDICT_CLASS, VERDICT_ORDER  # noqa: F401  (re-exported)
_LEAN = {"structural_diff": 0, "content_diffs": 0, "traceback": 0,
         "diff_image_b64": 0, "api_calls": 0}

# a page that failed to load / blew up in the harness leaves a partial comparison
# doc; fill the keys the templates dereference so it can't 500 the render
_CASE_DEFAULTS = {"tags": [], "notes": [], "timing": [], "weight": [],
                  "structural_diff": [], "content_diffs": [], "content_diff_counts": {},
                  "pixel_diff": {}, "api_calls": {}, "invariants": {}}


def _fill(d: dict) -> dict:
    for k, v in _CASE_DEFAULTS.items():
        d.setdefault(k, v)
    return d


def _oid(x) -> ObjectId:
    return x if isinstance(x, ObjectId) else ObjectId(x)


def _unzip(blob) -> str:
    if not blob:
        return ""
    try:
        return zlib.decompress(bytes(blob)).decode("utf-8", "replace")
    except Exception:
        return ""


# ── runs list (paginated) ─────────────────────────────────────────────────

def list_runs(page: int = 1, per: int = 50) -> tuple[list[dict], int]:
    total = db().runs.count_documents({})
    cur = (db().runs.find().sort("created_at", -1)
           .skip(max(0, (page - 1) * per)).limit(per))
    return [as_public(r) for r in cur], total


def get_run(run_id) -> dict | None:
    return as_public(db().runs.find_one({"_id": _oid(run_id)}))


# ── case rows for a run (filtered + paginated) ────────────────────────────

def _case_query(run_id, f: dict) -> dict:
    q: dict = {"run_id": _oid(run_id)}
    if f.get("verdict"):
        q["verdict"] = f["verdict"]
    if f.get("kind"):
        q["kind"] = f["kind"]
    if f.get("type"):
        q["type"] = f["type"]
    if f.get("q"):
        q["path"] = {"$regex": f["q"], "$options": "i"}
    if f.get("only") == "regress":
        q["timing_regressed"] = True
    return q


def run_case_rows(run_id, f: dict, page: int = 1, per: int = 50) -> tuple[list[dict], int]:
    q = _case_query(run_id, f)
    total = db().comparisons.count_documents(q)
    cur = db().comparisons.find(q, _LEAN)
    rows = []
    for c in cur:
        c = as_public(c)
        c["verdict_class"] = VERDICT_CLASS.get(c.get("verdict"), "")
        cd = c.get("content_diff_counts") or {}
        c["susp"] = cd.get("suspicious", 0)
        c["data"] = cd.get("data", 0)
        c["pixel_pct"] = (c.get("pixel_diff") or {}).get("pct")
        rows.append(c)
    rows.sort(key=lambda r: (VERDICT_ORDER.index(r["verdict"]) if r.get("verdict") in VERDICT_ORDER else 9,
                             r.get("path", "")))
    start = max(0, (page - 1) * per)
    return rows[start:start + per], total


def run_case_rows_all(run_id, f: dict) -> list[dict]:
    rows, _ = run_case_rows(run_id, f, page=1, per=10 ** 9)
    return rows


# ── whole-run report (every case, full detail — for the HTML export) ──────

def run_report(run_id, f: dict, *, images: bool = True) -> dict:
    run = get_run(run_id)
    if not run:
        return {}
    rid = _oid(run_id)
    comps = list(db().comparisons.find(_case_query(run_id, f), {"diff_image_b64": 0}))

    # Screenshots only for pages worth a look. ONE_SIDED (old site's JS error)
    # keeps images for nearly every case, and embedding all of them runs to GBs.
    review = {c["case_id"] for c in comps if (
        c.get("verdict") in ("SUSPICIOUS", "LAYOUT_DIFF", "ERROR")
        or ((c.get("pixel_diff") or {}).get("pct") or 0) > 1)}
    shot_ids = list(review) if images else []
    # pages the release section links to also get a detail section
    rel = release_readiness(run_id)
    for x in [*(rel.get("pixel") or {}).get("under", []), *(rel.get("pixel") or {}).get("cleared", []),
              *rel.get("data_layout", []), *rel.get("blockers", [])[:50],
              *rel.get("review", [])[:50], *rel.get("slower", [])]:
        if x.get("case_id"):
            review.add(_oid(x["case_id"]))
    diffs = {c["case_id"]: c.get("diff_image_b64") for c in db().comparisons.find(
        {"run_id": rid, "case_id": {"$in": shot_ids}}, {"case_id": 1, "diff_image_b64": 1})}
    shots = {(c["case_id"], c["server"]): c.get("screenshot_b64") for c in db().page_captures.find(
        {"run_id": rid, "case_id": {"$in": shot_ids}}, {"case_id": 1, "server": 1, "screenshot_b64": 1})}

    caps: dict = {}
    for c in db().page_captures.find(
        {"run_id": rid, "case_id": {"$in": [c["case_id"] for c in comps]}},
        {"screenshot_b64": 0, "content_text_gz": 0, "content_html_gz": 0}
    ):
        c["screenshot_b64"] = shots.get((c["case_id"], c["server"]), "")
        caps.setdefault(str(c["case_id"]), {})[c["server"]] = as_public(c)

    cases = []
    for comp in comps:
        comp["diff_image_b64"] = diffs.get(comp["case_id"], "")
        d = _fill(as_public(comp))
        d["captures"] = caps.get(str(comp["case_id"]), {})
        d["verdict_class"] = VERDICT_CLASS.get(d.get("verdict"), "")
        d["review"] = comp["case_id"] in review
        if not images:
            d.pop("diff_image_b64", None)
        cases.append(d)
    cases.sort(key=lambda r: (VERDICT_ORDER.index(r["verdict"]) if r.get("verdict") in VERDICT_ORDER else 9,
                              r.get("path", "")))

    ov = run_overview(run_id)
    pixel_thr = ((run.get("config_snapshot") or {}).get("compare") or {}).get("pixel_diff_pct", 2.0)
    return {"run": run, "summary": run.get("summary") or {},
            "by_kind": ov.get("by_kind", {}), "n_cases_total": ov.get("n_cases", 0),
            "cases": cases, "rows": run_case_rows_all(run_id, f), "pixel_thr": pixel_thr,
            "release": rel}


# ── run overview (headline numbers, no huge lists) ────────────────────────

def run_overview(run_id) -> dict:
    run = get_run(run_id)
    if not run:
        return {}
    pipe = [{"$match": {"run_id": _oid(run_id)}},
            {"$group": {"_id": {"kind": "$kind", "verdict": "$verdict"}, "n": {"$sum": 1}}}]
    by_kind: dict = {}
    for g in db().comparisons.aggregate(pipe):
        k, v = g["_id"]["kind"], g["_id"]["verdict"]
        by_kind.setdefault(k, {x: 0 for x in VERDICT_ORDER})[v] = g["n"]
    return {"run": run, "summary": run.get("summary") or {}, "by_kind": by_kind,
            "n_cases": db().comparisons.count_documents({"run_id": _oid(run_id)})}


# ── release readiness (pages tested, speed, confidence, go / no-go) ───────

_SPEED_METRICS = ["settle_ms", "load", "requests", "bytes_kb"]


def _median(xs: list) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _rows_by_metric(c: dict) -> dict:
    return {r["metric"]: r for r in (c.get("timing") or []) + (c.get("weight") or [])}


def release_readiness(run_id) -> dict:
    from .corpus_spec import BROWSE_COLLECTIONS, PROFILE_TYPES

    run = get_run(run_id) or {}
    comps = list(db().comparisons.find(
        {"run_id": _oid(run_id)},
        {"kind": 1, "type": 1, "tags": 1, "verdict": 1, "worse_server": 1,
         "timing": 1, "weight": 1, "timing_regressed": 1, "path": 1, "case_id": 1,
         "layout_recheck.template_match": 1}))
    n = len(comps)

    # pages tested
    by_kind: dict = {}
    profiles: dict = {t: {"n": 0, "clean": 0} for t in PROFILE_TYPES}
    for c in comps:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1
        if c["kind"] == "profile":
            p = profiles.setdefault(c.get("type") or "?", {"n": 0, "clean": 0})
            p["n"] += 1
            if c.get("verdict") in ("PASS", "DATA_ONLY") or (
                    c.get("verdict") == "ONE_SIDED" and c.get("worse_server") == "a"):
                p["clean"] += 1
    browse_seen = {c.get("type") for c in comps if c["kind"] == "browse"}
    search = [c for c in comps if c["kind"] == "search"]
    n_complex = sum(1 for c in search if "complex" in (c.get("tags") or []))
    search_types = sorted({c.get("type") for c in search if c.get("type")})

    # speed — median % change (B vs A) per metric, overall and per page kind
    def _speed(rows):
        out = {}
        for m in _SPEED_METRICS:
            pcts = [_rows_by_metric(c).get(m, {}).get("pct") for c in rows]
            pcts = [p for p in pcts if p is not None]
            out[m] = {"median_pct": _median(pcts), "n": len(pcts),
                      "better": sum(1 for p in pcts if p < 0)}
        return out
    speed = {"all": _speed(comps)}
    for k in sorted(by_kind):
        speed[k] = _speed([c for c in comps if c["kind"] == k])
    headline = speed["all"]["settle_ms"]
    faster_share = (headline["better"] / headline["n"]) if headline["n"] else 0.0
    m_settle = headline["median_pct"]
    m_bytes = speed["all"]["bytes_kb"]["median_pct"]
    m_req = speed["all"]["requests"]["median_pct"]
    if m_settle is None:
        speed_verdict = "not measured"
    elif m_settle <= -5 and faster_share >= 0.6:
        speed_verdict = "faster"
    elif m_settle >= 5 and faster_share <= 0.4:
        speed_verdict = "slower"
    else:
        speed_verdict = "no clear change"

    # findings that block / need a look
    def _list(pred):
        return [{"path": c["path"], "kind": c["kind"], "verdict": c.get("verdict"),
                 "case_id": str(c.get("case_id"))}
                for c in comps if pred(c)]
    def _data_layout(c):  # list-page layout diff that the row-template re-check cleared
        return c.get("verdict") == "LAYOUT_DIFF" and (c.get("layout_recheck") or {}).get("template_match")
    data_layout = _list(_data_layout)
    blockers = _list(lambda c: (c.get("verdict") in ("LAYOUT_DIFF", "ERROR") and not _data_layout(c)) or (
        c.get("verdict") == "ONE_SIDED" and c.get("worse_server") == "b"))
    review = _list(lambda c: c.get("verdict") == "SUSPICIOUS")
    # "slower" = the page finished settling measurably later (not just one sub-metric)
    slower = _list(lambda c: _rows_by_metric(c).get("settle_ms", {}).get("regressed"))

    # isolated re-test (cli.py retest): a flag raised under load counts only if
    # the same page is still flagged when re-run with nothing else on the servers
    retest = None
    if run.get("retest_run"):
        rt = {str(c["case_id"]): c for c in db().comparisons.find(
            {"run_id": _oid(run["retest_run"])},
            {"case_id": 1, "verdict": 1, "worse_server": 1, "timing": 1, "weight": 1,
             "layout_recheck.template_match": 1})}
        if rt:
            def _still(lst, pred):
                return [x for x in lst if x["case_id"] not in rt or pred(rt[x["case_id"]])]
            retest = {"run_id": str(run["retest_run"]), "n": len(rt),
                      "before": {"blockers": len(blockers), "review": len(review),
                                 "slower": len(slower)}}
            blockers = _still(blockers, lambda c: (c.get("verdict") in ("LAYOUT_DIFF", "ERROR")
                                                   and not _data_layout(c)) or (
                c.get("verdict") == "ONE_SIDED" and c.get("worse_server") == "b"))
            review = _still(review, lambda c: c.get("verdict") == "SUSPICIOUS")
            slower = _still(slower, lambda c: _rows_by_metric(c).get("settle_ms", {}).get("regressed"))

    # confidence — each check is shown in the report so the level is auditable
    samples = int(run.get("samples_per_case") or 0)
    n_err = sum(1 for c in comps if c.get("verdict") == "ERROR")
    missing_profiles = [t for t in PROFILE_TYPES if not profiles.get(t, {}).get("n")]
    missing_browse = [b for b in BROWSE_COLLECTIONS if b not in browse_seen]
    prof = (((run.get("config_snapshot") or {}).get("run") or {}).get("profiles") or {}).get(
        run.get("profile"), {})
    covers_browse = prof.get("browse_letters", "all") != []
    covers_search = prof.get("query_matrix", "full") != "none"
    times_pages = samples > 1          # a 1-sample run is a pixel / render check, not a timing one
    checks = [
        ("every profile type tested", not missing_profiles,
         "missing: " + ", ".join(missing_profiles) if missing_profiles else
         f"{len(PROFILE_TYPES)} types"),
        ("every browse collection tested", not missing_browse,
         "missing: " + ", ".join(missing_browse) if missing_browse else
         f"{len(BROWSE_COLLECTIONS)} collections, {by_kind.get('browse', 0)} pages"),
        ("complex search filters tested", n_complex >= 20,
         f"{len(search)} searches, {n_complex} complex, {len(search_types)} query shapes"),
        ("at least 20 profiles per type", all(profiles.get(t, {}).get("n", 0) >= 20
                                              for t in PROFILE_TYPES),
         ", ".join(f"{t} {profiles.get(t, {}).get('n', 0)}" for t in PROFILE_TYPES)),
        ("≥ 3 interleaved timing samples per page", samples >= 3, f"{samples} per page"),
        ("harness errors under 2% of pages", n and n_err / n < 0.02, f"{n_err} of {n}"),
        ("speed result is consistent", faster_share >= 0.7 or faster_share <= 0.3,
         f"{faster_share:.0%} of pages faster on B (settle time)"),
    ]
    skip = set()
    if not covers_browse:
        skip.add("every browse collection tested")
    if not covers_search:
        skip.add("complex search filters tested")
    if not times_pages:
        skip |= {"≥ 3 interleaved timing samples per page", "speed result is consistent"}
    checks = [c for c in checks if c[0] not in skip]

    # pixel match — share of screenshot pixels that are the same on A and B
    pixel_thr = float(((run.get("config_snapshot") or {}).get("compare") or {}).get("pixel_diff_pct", 2.0))
    shots = list(db().comparisons.find({"run_id": _oid(run_id), "pixel_diff.pct": {"$ne": None}},
                                       {"path": 1, "kind": 1, "case_id": 1, "pixel_diff.pct": 1,
                                        "layout_recheck.template_match": 1}))
    under = sorted(({"path": c["path"], "kind": c["kind"], "case_id": str(c["case_id"]),
                     "match": round(100 - c["pixel_diff"]["pct"], 1),
                     "data": bool((c.get("layout_recheck") or {}).get("template_match"))}
                    for c in shots if c["pixel_diff"]["pct"] > pixel_thr), key=lambda x: x["match"])
    # isolated pixel re-check (cli.py retest-pixel): a page counts as under the
    # threshold only if it is still under when re-run with nothing else loading
    cleared = []
    if run.get("pixel_retest_run") and under:
        rt = {str(c["case_id"]): round(100 - c["pixel_diff"]["pct"], 1) for c in db().comparisons.find(
            {"run_id": _oid(run["pixel_retest_run"]), "pixel_diff.pct": {"$ne": None}},
            {"case_id": 1, "pixel_diff.pct": 1})}
        for x in under:
            x["retest"] = rt.get(x["case_id"])
        cleared = [x for x in under if x["retest"] is not None and x["retest"] >= 100 - pixel_thr]
        under = [x for x in under if x not in cleared]
    matches = sorted(100 - c["pixel_diff"]["pct"] for c in shots)
    pixel = {"n": len(shots), "thr_match": round(100 - pixel_thr, 1), "under": under, "cleared": cleared,
             "median": _median(matches), "min": matches[0] if matches else None}

    # every-page sweep (pv/sweep.py) — whole-population check of the types it covered
    from . import sweep as sweep_mod
    sw = sweep_mod.summary()
    sweep_problems = sum(v["checked"] - v["ok"] for v in sw.values())
    if sw:
        complete = [t for t, v in sw.items() if v["n_records"] and v["checked"] >= v["n_records"]]
        checks.append(("every page of the swept types checked", len(complete) == len(sw),
                       ", ".join(f"{t} {v['checked']}/{v['n_records']}" for t, v in sw.items())))
    passed = sum(1 for _, ok, _ in checks if ok)
    confidence = ("High" if passed == len(checks) else
                  "Medium" if passed >= len(checks) - 2 else "Low")

    if run.get("status") != "completed":
        decision, reason = "NO-GO", f"run is {run.get('status')}, not completed"
    elif blockers or sweep_problems:
        bits = []
        if blockers:
            bits.append(f"{len(blockers)} page(s) regressed on the candidate")
        if sweep_problems:
            bits.append(f"{sweep_problems} profile(s) failed the every-page check on B")
        decision, reason = "NO-GO", "; ".join(bits)
    elif review or speed_verdict == "slower" or confidence == "Low":
        bits = []
        if review:
            bits.append(f"{len(review)} suspicious text change(s) to confirm")
        if speed_verdict == "slower":
            bits.append("candidate is slower overall")
        if confidence == "Low":
            bits.append("low confidence")
        decision, reason = "GO AFTER REVIEW", "; ".join(bits)
    else:
        decision, reason = "GO", "no regressions on the candidate"

    return {"n": n, "by_kind": by_kind, "profiles": profiles, "n_profiles": by_kind.get("profile", 0),
            "n_search": len(search), "n_complex": n_complex, "search_types": search_types,
            "speed": speed, "speed_metrics": _SPEED_METRICS, "speed_verdict": speed_verdict,
            "faster_share": faster_share, "m_settle": m_settle, "m_bytes": m_bytes, "m_req": m_req,
            "blockers": blockers, "review": review, "slower": slower, "data_layout": data_layout, "retest": retest,
            "notes": run.get("release_notes") or [],
            "checks": checks, "confidence": confidence, "decision": decision, "reason": reason,
            "sweep": sw, "sweep_problems": sweep_problems, "pixel": pixel,
            "sweep_checked": sum(v["checked"] for v in sw.values())}


# ── single case detail ───────────────────────────────────────────────────

def case_detail(run_id, case_id) -> dict | None:
    comp = db().comparisons.find_one({"run_id": _oid(run_id), "case_id": _oid(case_id)})
    if not comp:
        return None
    caps = {}
    for c in db().page_captures.find({"run_id": _oid(run_id), "case_id": _oid(case_id)}):
        c["content_text"] = _unzip(c.pop("content_text_gz", None))
        c.pop("content_html_gz", None)
        caps[c["server"]] = as_public(c)
    out = _fill(as_public(comp))
    out["captures"] = caps
    out["verdict_class"] = VERDICT_CLASS.get(out.get("verdict"), "")
    return out


def case_rendered_html(run_id, case_id, server: str = "a") -> str:
    doc = db().page_captures.find_one(
        {"run_id": _oid(run_id), "case_id": _oid(case_id), "server": server},
        {"content_html_gz": 1})
    return _unzip((doc or {}).get("content_html_gz"))


# ── corpus browser (paginated) ───────────────────────────────────────────

def corpus_page(f: dict, page: int = 1, per: int = 50) -> tuple[list[dict], int]:
    q: dict = {}
    if f.get("kind"):
        q["kind"] = f["kind"]
    if f.get("type"):
        q["type"] = f["type"]
    if f.get("tag"):
        q["tags"] = f["tag"]
    if f.get("q"):
        q["path"] = {"$regex": f["q"], "$options": "i"}
    total = db().corpus.count_documents(q)
    cur = (db().corpus.find(q).sort([("kind", 1), ("type", 1), ("path", 1)])
           .skip(max(0, (page - 1) * per)).limit(per))
    return [as_public(d) for d in cur], total
