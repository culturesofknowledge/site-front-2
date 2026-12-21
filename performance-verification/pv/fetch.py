"""Load pages on both servers (interleaved) and capture everything we compare."""
from __future__ import annotations

import base64
import io
import re
import statistics
import time
from dataclasses import dataclass, field

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout

try:
    from PIL import Image

    _HAVE_PIL = True
except Exception:  # pragma: no cover
    _HAVE_PIL = False


_NAV_TIMING_JS = """() => {
  const n = performance.getEntriesByType('navigation')[0] || {};
  const paints = performance.getEntriesByType('paint') || [];
  const fcp = (paints.find(p => p.name === 'first-contentful-paint') || {}).startTime;
  return {
    ttfb: n.responseStart || 0,
    dcl: n.domContentLoadedEventEnd || 0,
    load: n.loadEventEnd || 0,
    fcp: fcp || 0,
    dom_nodes: document.getElementsByTagName('*').length,
  };
}"""

_API_HINTS = ("/solr/", "/results", "/stats-new", "/result-enrichment",
              "/collection-year-data", "/manifestation-data", "/select?")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass
class Sample:
    ttfb: float = 0.0
    dcl: float = 0.0
    load: float = 0.0
    fcp: float = 0.0
    settle_ms: float = 0.0
    content_ready: bool = True
    ok: bool = True


@dataclass
class PageCapture:
    server: str
    path: str
    final_url: str = ""
    status: int = 0
    redirected: bool = False
    title: str = ""
    ok: bool = False
    error: str = ""
    content_ready: bool = True

    content_html: str = ""
    content_text: str = ""
    chrome_text: str = ""
    dom_nodes: int = 0

    console_errors: list = field(default_factory=list)
    js_page_errors: list = field(default_factory=list)

    request_count: int = 0
    request_bytes: int = 0
    api_calls: dict = field(default_factory=dict)

    samples: list = field(default_factory=list)
    screenshot_b64: str = ""

    def median(self, attr: str) -> float:
        vals = [getattr(s, attr) for s in self.samples if s.ok and getattr(s, attr) > 0]
        return round(statistics.median(vals), 1) if vals else 0.0

    def p95(self, attr: str) -> float:
        vals = sorted(getattr(s, attr) for s in self.samples if s.ok and getattr(s, attr) > 0)
        if not vals:
            return 0.0
        return round(vals[min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))], 1)

    def timing_summary(self) -> dict:
        keys = ("ttfb", "dcl", "load", "fcp", "settle_ms")
        return {
            "median": {k: self.median(k) for k in keys},
            "p95": {k: self.p95(k) for k in keys},
            "samples": [vars(s) for s in self.samples],
            "content_ready_samples": sum(1 for s in self.samples if s.ok and s.content_ready),
        }


def _api_key(url: str, base: str) -> str | None:
    if not any(h in url for h in _API_HINTS):
        return None
    u = _UUID_RE.sub("<uuid>", url.replace(base, "")).split("?")[0]
    return u[:120] or "/"


def _downscale_jpeg(png: bytes, max_w: int, q: int) -> bytes:
    if not _HAVE_PIL:
        return png
    try:
        img = Image.open(io.BytesIO(png)).convert("RGB")
        if img.width > max_w:
            img = img.resize((max_w, int(img.height * max_w / img.width)), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=q, optimize=True)
        return out.getvalue()
    except Exception:
        return png


_REGION_JS = """(sels) => {
  for (const s of sels) { const el = document.querySelector(s);
    if (el) return {html: el.outerHTML, text: el.innerText}; }
  const b = document.body; return {html: b?b.outerHTML:'', text: b?b.innerText:''};
}"""

# "content ready" = the content region is populated and not still showing
# edges' loading placeholders. Used with page.wait_for_function.
_CONTENT_READY_JS = """(sels) => {
  let el = null;
  for (const s of sels) { el = document.querySelector(s); if (el) break; }
  if (!el) el = document.body;
  const t = (el.innerText || '').replace(/\\s+/g,' ').trim();
  if (t.length < 12) return false;
  const low = t.toLowerCase();
  const hits = (low.match(/loading|please wait|fetching more results/g) || []).length;
  if (hits >= 1 && t.length < 600) return false;      // still mostly placeholders
  if (el.querySelector('.loading')) return false;
  return true;
}"""


def _wait_content_ready(page, anchors, ready_timeout_s) -> bool:
    try:
        page.wait_for_function(_CONTENT_READY_JS, arg=anchors,
                               timeout=int(ready_timeout_s * 1000))
        return True
    except (PWTimeout, PWError):
        return False
_CHROME_JS = """() => {
  const p=[]; const n=document.querySelector('nav,.top-bar,header');
  const f=document.querySelector('footer,.footer,#footer');
  if(n)p.push(n.innerText); if(f)p.push(f.innerText); return p.join('\\n---\\n');
}"""


def _screenshot_b64(page, *, full_page, max_height, max_w, q, timeout_ms) -> str:
    try:
        kwargs = {"timeout": timeout_ms}
        if full_page:
            try:
                h = int(page.evaluate("document.documentElement.scrollHeight") or 0)
            except Exception:
                h = 0
            if h and h > max_height:
                vw = page.viewport_size["width"] if page.viewport_size else 1440
                kwargs["clip"] = {"x": 0, "y": 0, "width": vw, "height": max_height}
            else:
                kwargs["full_page"] = True
        png = page.screenshot(**kwargs)
        return base64.b64encode(_downscale_jpeg(png, max_w, q)).decode("ascii")
    except Exception:
        return ""


def _load_once(server_ctx, path, *, timeout_s, settle_s, ready_timeout_s, want_detail,
               content_anchors, screenshot, ss_full_page, ss_max_h, ss_max_w, ss_q):
    """One navigation. Returns (Sample, detail_dict|None)."""
    server = server_ctx.server
    base = server["url"]
    url = base.rstrip("/") + "/" + path.lstrip("/")
    timeout_ms = int(timeout_s * 1000)

    page = server_ctx.new_page()
    s = Sample()
    counters = {"n": 0, "bytes": 0}
    api: dict = {}
    cerr: list = []
    perr: list = []

    def _on_response(resp):
        counters["n"] += 1
        try:
            cl = resp.headers.get("content-length")
            counters["bytes"] += int(cl) if cl else len(resp.body())
        except Exception:
            pass
        k = _api_key(resp.url, base)
        if k:
            api[k] = api.get(k, 0) + 1

    page.on("response", _on_response)
    page.on("console", lambda m: cerr.append(m.text[:300])
            if m.type == "error" and "favicon" not in m.text else None)
    page.on("pageerror", lambda e: perr.append(str(e)[:300]))

    detail = None
    t0 = time.time()
    try:
        nav = page.goto(url, wait_until="commit", timeout=timeout_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=timeout_ms)
        except PWTimeout:
            pass
        content_ready = _wait_content_ready(page, content_anchors, ready_timeout_s)
        time.sleep(min(settle_s, 1.2))
        s.settle_ms = round((time.time() - t0) * 1000, 1)
        s.content_ready = content_ready
        nt = page.evaluate(_NAV_TIMING_JS)
        s.ttfb, s.dcl, s.load, s.fcp = nt["ttfb"], nt["dcl"], nt["load"], nt["fcp"]
        s.ok = True

        if want_detail:
            region = page.evaluate(_REGION_JS, content_anchors)
            detail = {
                "status": nav.status if nav else 0,
                "final_url": page.url,
                "redirected": page.url.rstrip("/") != url.rstrip("/"),
                "title": (page.title() or "")[:300],
                "dom_nodes": nt.get("dom_nodes", 0),
                "content_ready": content_ready,
                "console_errors": list(cerr),
                "js_page_errors": list(perr),
                "request_count": counters["n"],
                "request_bytes": counters["bytes"],
                "api_calls": dict(api),
                "content_html": region.get("html", "")[:2_000_000],
                "content_text": region.get("text", "")[:500_000],
                "chrome_text": (page.evaluate(_CHROME_JS) or "")[:20_000],
                "screenshot_b64": "",
            }
            if screenshot:
                detail["screenshot_b64"] = _screenshot_b64(
                    page, full_page=ss_full_page, max_height=ss_max_h,
                    max_w=ss_max_w, q=ss_q, timeout_ms=timeout_ms)
    except (PWError, PWTimeout) as exc:
        s.ok = False
        if want_detail:
            detail = {"error": f"{type(exc).__name__}: {exc}"[:500]}
    finally:
        try:
            page.close()
        except Exception:
            pass
    return s, detail


def _apply_detail(cap: PageCapture, detail: dict | None):
    if not detail:
        cap.ok = False
        cap.error = "no detail captured"
        return
    if "error" in detail and len(detail) == 1:
        cap.ok = False
        cap.error = detail["error"]
        return
    cap.ok = True
    for k, v in detail.items():
        setattr(cap, k, v)


def capture_pair(ctx_a, ctx_b, path, *, samples, timeout_s, settle_s, ready_timeout_s,
                 content_anchors, screenshot, ss_full_page, ss_max_h, ss_max_w, ss_q
                 ) -> tuple[PageCapture, PageCapture]:
    cap_a = PageCapture(server="a", path=path)
    cap_b = PageCapture(server="b", path=path)
    sopts = dict(screenshot=screenshot, ss_full_page=ss_full_page,
                 ss_max_h=ss_max_h, ss_max_w=ss_max_w, ss_q=ss_q)
    for i in range(max(1, samples)):
        want = i == 0
        sa, da = _load_once(ctx_a, path, timeout_s=timeout_s, settle_s=settle_s,
                            ready_timeout_s=ready_timeout_s, want_detail=want,
                            content_anchors=content_anchors, **sopts)
        sb, dbt = _load_once(ctx_b, path, timeout_s=timeout_s, settle_s=settle_s,
                             ready_timeout_s=ready_timeout_s, want_detail=want,
                             content_anchors=content_anchors, **sopts)
        cap_a.samples.append(sa)
        cap_b.samples.append(sb)
        if want:
            _apply_detail(cap_a, da)
            _apply_detail(cap_b, dbt)
    return cap_a, cap_b


ANCHORS_BY_KIND = {
    "profile": ["#profile-display"],
    "search": ["#emlo-results"],
    "browse": ["#browse-content"],
    "static": ["#content", "main", ".content"],
}
