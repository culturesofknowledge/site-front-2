"""Compare two PageCaptures (server A vs server B) into a verdict + detail."""
from __future__ import annotations

import difflib

from . import classify, fingerprint, imagediff, invariants, normalize
from .fetch import PageCapture

PASS = "PASS"
DATA_ONLY = "DATA_ONLY"
SUSPICIOUS = "SUSPICIOUS"
ONE_SIDED = "ONE_SIDED"          # invariant error / status on exactly one server
LAYOUT_DIFF = "LAYOUT_DIFF"
ERROR = "ERROR"                  # both sides failed, or harness could not compare

_SEVERITY = {PASS: 0, DATA_ONLY: 1, SUSPICIOUS: 2, ONE_SIDED: 3, LAYOUT_DIFF: 4, ERROR: 5}

# page kinds where A and B address the *same* record, so a visual/text diff is real
SAME_DATA_KINDS = {"profile", "static"}


def _timing_row(cap_a, cap_b, attr, pct_thr, ms_thr) -> dict:
    a, b = cap_a.median(attr), cap_b.median(attr)
    delta = round(b - a, 1)
    pct = round((delta / a) * 100, 1) if a else 0.0
    return {"metric": attr, "a": a, "b": b, "delta": delta, "pct": pct,
            "regressed": bool(a and delta > ms_thr and pct > pct_thr),
            "improved": bool(a and -delta > ms_thr and -pct > pct_thr)}


def _weight_row(name, a, b, pct_thr) -> dict:
    delta = round(b - a, 1)
    pct = round((delta / a) * 100, 1) if a else 0.0
    return {"metric": name, "a": a, "b": b, "delta": delta, "pct": pct,
            "regressed": bool(a and pct > pct_thr and delta > 0),
            "improved": bool(a and pct < -pct_thr)}


def _structural_diff(lines_a, lines_b) -> list[str]:
    return list(difflib.unified_diff(lines_a, lines_b, "A", "B", n=2, lineterm=""))


def _content_diffs(text_a, text_b, page_kind) -> list[dict]:
    a_lines = [l for l in text_a.splitlines() if l.strip()]
    b_lines = [l for l in text_b.splitlines() if l.strip()]
    sm = difflib.SequenceMatcher(a=a_lines, b=b_lines, autojunk=False)
    diffs: list[dict] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op == "replace":
            for k in range(max(i2 - i1, j2 - j1)):
                la = a_lines[i1 + k] if i1 + k < i2 else ""
                lb = b_lines[j1 + k] if j1 + k < j2 else ""
                if not la:
                    cls = classify.classify_presence(lb, side="b", page_kind=page_kind)
                elif not lb:
                    cls = classify.classify_presence(la, side="a", page_kind=page_kind)
                else:
                    cls = classify.classify_line_change(la, lb, page_kind=page_kind)
                diffs.append({"op": "change", "a": la[:400], "b": lb[:400], "class": cls})
        elif op == "delete":
            for k in range(i1, i2):
                diffs.append({"op": "only_a", "a": a_lines[k][:400], "b": "",
                              "class": classify.classify_presence(a_lines[k], side="a", page_kind=page_kind)})
        elif op == "insert":
            for k in range(j1, j2):
                diffs.append({"op": "only_b", "a": "", "b": b_lines[k][:400],
                              "class": classify.classify_presence(b_lines[k], side="b", page_kind=page_kind)})
    return diffs


def compare(case: dict, cap_a: PageCapture, cap_b: PageCapture, cfg) -> dict:
    kind = case["kind"]
    sa, sb = cfg.server_a, cfg.server_b
    buckets = cfg.sibling_run_buckets
    same_data = kind in SAME_DATA_KINDS

    inv_a = invariants.check(cap_a, page_kind=kind)
    inv_b = invariants.check(cap_b, page_kind=kind)

    result: dict = {
        "run_id": None, "case_id": case["_id"], "kind": kind, "path": case["path"],
        "type": case.get("type"), "tags": case.get("tags", []), "same_data": same_data,
        "url_a": sa["url"].rstrip("/") + "/" + case["path"].lstrip("/"),
        "url_b": sb["url"].rstrip("/") + "/" + case["path"].lstrip("/"),
        "invariants": {"a": inv_a, "b": inv_b}, "notes": [],
    }

    if not cap_a.ok or not cap_b.ok:
        result["verdict"] = ERROR
        result["notes"].append(f"page load failed on "
                               f"{'A ' if not cap_a.ok else ''}{'B' if not cap_b.ok else ''}".strip())
        for k in ("timing", "weight", "structural_diff", "content_diffs"):
            result[k] = []
        result["pixel_diff"] = {"pct": None}
        return result

    # ── structural fingerprint ────────────────────────────────────────────
    fp_a, lines_a = fingerprint.fingerprint(cap_a.content_html, sa, sb, buckets)
    fp_b, lines_b = fingerprint.fingerprint(cap_b.content_html, sa, sb, buckets)
    struct_diff = [] if fp_a == fp_b else _structural_diff(lines_a, lines_b)
    result["fingerprint_a"] = fp_a
    result["fingerprint_b"] = fp_b
    result["structural_diff"] = struct_diff[:400]

    chrome_a = normalize.text(cap_a.chrome_text, sa, sb)
    chrome_b = normalize.text(cap_b.chrome_text, sa, sb)
    if chrome_a != chrome_b:
        result["notes"].append("site header/footer text differs between servers")

    # ── content text diff (classified) ───────────────────────────────────
    ta = normalize.text(cap_a.content_text, sa, sb)
    tb = normalize.text(cap_b.content_text, sa, sb)
    cdiffs = _content_diffs(ta, tb, kind)
    result["content_diffs"] = cdiffs[:500]
    n_susp = sum(1 for d in cdiffs if d["class"] == classify.SUSPICIOUS)
    n_data = sum(1 for d in cdiffs if d["class"] == classify.DATA)
    result["content_diff_counts"] = {"suspicious": n_susp, "data": n_data}

    # ── pixel diff (always computed) ─────────────────────────────────────
    pd = imagediff.diff(cap_a.screenshot_b64, cap_b.screenshot_b64,
                        max_width=cfg.screenshot_max_width, quality=cfg.screenshot_jpeg_quality)
    result["pixel_diff"] = {"pct": pd.get("pct"), "w": pd.get("w"), "h": pd.get("h")}
    result["_diff_image_b64"] = pd.get("diff_b64", "")   # popped by runner for storage policy
    pixel_over = bool(same_data and pd.get("pct") is not None
                      and pd["pct"] > cfg.pixel_diff_pct)

    # ── timing / weight ─────────────────────────────────────────────────
    result["timing"] = [_timing_row(cap_a, cap_b, m, cfg.timing_regression_pct,
                                    cfg.timing_regression_ms)
                        for m in ("ttfb", "fcp", "dcl", "load", "settle_ms")]
    result["weight"] = [
        _weight_row("requests", cap_a.request_count, cap_b.request_count, cfg.timing_regression_pct),
        _weight_row("bytes_kb", round(cap_a.request_bytes / 1024, 1),
                    round(cap_b.request_bytes / 1024, 1), cfg.timing_regression_pct),
        _weight_row("dom_nodes", cap_a.dom_nodes, cap_b.dom_nodes, cfg.timing_regression_pct),
    ]
    result["api_calls"] = {"a": cap_a.api_calls, "b": cap_b.api_calls}
    result["timing_regressed"] = any(r["regressed"] for r in result["timing"])
    result["timing_improved"] = any(r["improved"] for r in result["timing"])

    # ── verdict ─────────────────────────────────────────────────────────
    def _notload(inv):
        return any("never finished loading" in f["msg"] for f in inv)

    a_err = any(f["level"] == "error" for f in inv_a)
    b_err = any(f["level"] == "error" for f in inv_b)
    a_warn = any(f["level"] == "warn" for f in inv_a)
    b_warn = any(f["level"] == "warn" for f in inv_b)
    a_notload, b_notload = _notload(inv_a), _notload(inv_b)
    result["content_ready"] = {"a": not a_notload, "b": not b_notload}
    status_mismatch = not (cap_a.status in (0, 200, 301, 302)
                           and cap_b.status in (0, 200, 301, 302)) and cap_a.status != cap_b.status

    if a_notload and b_notload:
        verdict = ERROR
        result["notes"].append(
            "content never finished loading on EITHER server — page too slow / stuck; "
            "nothing meaningful to compare")
    elif a_notload != b_notload:
        verdict = ONE_SIDED
        result["worse_server"] = "b" if b_notload else "a"
        result["notes"].append(
            f"server {result['worse_server'].upper()}'s content never finished loading "
            f"(still 'Loading…' after {cfg.content_ready_timeout_s:.0f}s) — "
            f"{'the CANDIDATE (B) is slower / broken here' if b_notload else 'server A is slower here'}")
    elif a_err != b_err or status_mismatch:
        verdict = ONE_SIDED
        result["worse_server"] = "b" if (b_err and not a_err) or (
            status_mismatch and cap_b.status >= 400) else "a"
        result["notes"].append(
            f"issue on server {result['worse_server'].upper()} only "
            f"({'candidate regressed' if result['worse_server'] == 'b' else 'candidate is the clean side'})")
    elif struct_diff:
        verdict = LAYOUT_DIFF
    elif pixel_over:
        verdict = LAYOUT_DIFF
        result["notes"].append(
            f"DOM shape matches but screenshots differ by {pd['pct']}% "
            f"(> {cfg.pixel_diff_pct}% threshold) on a same-record page — CSS/render change")
    elif n_susp:
        verdict = SUSPICIOUS
    elif n_data:
        verdict = DATA_ONLY
    else:
        verdict = PASS

    if verdict in (PASS, DATA_ONLY) and (a_warn or b_warn):
        verdict = SUSPICIOUS

    result["verdict"] = verdict
    return result


def worse(a: str, b: str) -> str:
    return a if _SEVERITY.get(a, 0) >= _SEVERITY.get(b, 0) else b
