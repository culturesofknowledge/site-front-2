"""Post-run re-check of LAYOUT_DIFF findings on list pages (browse / search),
using fingerprint.template_lines on the stored rendered HTML of A and B. A
finding whose row templates + page skeleton match is a data difference (the
servers hold different records), not a layout regression. Result is stored on
the comparison as `layout_recheck` and read by report.release_readiness."""
from __future__ import annotations

import difflib
import zlib

from bson.objectid import ObjectId

from . import fingerprint
from .db import db

LIST_KINDS = ("browse", "search", "static")  # "static" incl. /browse + /forms/advanced, which render result tables


def _html(run_id, case_id, server) -> tuple[str, bool]:
    d = db().page_captures.find_one({"run_id": run_id, "case_id": case_id, "server": server},
                                    {"content_html_gz": 1})
    raw = zlib.decompress(bytes(d["content_html_gz"])).decode("utf-8", "replace") if d and d.get(
        "content_html_gz") else ""
    return raw, len(raw) >= 2_000_000


def recheck_run(cfg, run_id, log=print) -> dict:
    rid = run_id if isinstance(run_id, ObjectId) else ObjectId(run_id)
    q = {"run_id": rid, "verdict": "LAYOUT_DIFF", "kind": {"$in": list(LIST_KINDS)}}
    out = {"checked": 0, "data_only": 0, "still_layout": 0}
    for c in db().comparisons.find(q, {"case_id": 1, "path": 1}):
        (ha, ta), (hb, tb) = _html(rid, c["case_id"], "a"), _html(rid, c["case_id"], "b")
        la = fingerprint.template_lines(ha, cfg.server_a, cfg.server_b, cfg.sibling_run_buckets)
        lb = fingerprint.template_lines(hb, cfg.server_a, cfg.server_b, cfg.sibling_run_buckets)
        match = bool(la) and la == lb
        diff = [] if match else list(difflib.unified_diff(la, lb, "A", "B", n=2, lineterm=""))[:200]
        db().comparisons.update_one({"_id": c["_id"]}, {"$set": {"layout_recheck": {
            "template_match": match, "diff": diff, "truncated": ta or tb}}})
        out["checked"] += 1
        out["data_only" if match else "still_layout"] += 1
        if not match:
            log(f"  still differs: {c['path']}")
    return out
