"""Per-server sanity checks — must hold on each server regardless of data."""
from __future__ import annotations

import re

from .fetch import PageCapture

_LOADING_RE = re.compile(r"loading\W*(results)?|please wait|fetching more results", re.I)


def _still_loading(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    hits = len(_LOADING_RE.findall(t))
    # short region that is basically just placeholder(s)
    return hits >= 1 and len(t) < 600


def check(cap: PageCapture, *, page_kind: str) -> list[dict]:
    """Return a list of {level, msg} findings for a single-server capture."""
    out: list[dict] = []

    if not cap.ok:
        out.append({"level": "error", "msg": f"page failed to load: {cap.error or 'unknown'}"})
        return out

    if cap.status and cap.status >= 400:
        out.append({"level": "error", "msg": f"HTTP {cap.status}"})

    text = cap.content_text or ""

    # ── content never finished rendering ─────────────────────────────────
    if page_kind in ("profile", "search", "browse"):
        if _still_loading(text) or not getattr(cap, "content_ready", True):
            out.append({
                "level": "error",
                "msg": "content region never finished loading — still showing "
                       "'Loading…' after the wait window (page is very slow or stuck)",
            })
        elif len(text.strip()) < 25:
            out.append({"level": "error", "msg": f"content region rendered almost empty "
                                                 f"({len(text.strip())} chars)"})

    for e in cap.js_page_errors:
        out.append({"level": "error", "msg": f"JS pageerror: {e}"})
    for e in cap.console_errors:
        out.append({"level": "warn", "msg": f"console error: {e}"})

    if page_kind == "profile" and "short url" not in text.lower():
        out.append({"level": "warn", "msg": "profile missing Short URL block"})

    return out
