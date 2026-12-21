"""Playwright browser lifecycle, one per worker thread.

The sync Playwright API is not safe to share across threads, so each worker
owns a BrowserWorker (its own Playwright + Chromium process). Contexts are
created per (server) with that server's HTTP-Basic credentials and CDP network
throttling applied.
"""
from __future__ import annotations

from playwright.sync_api import Browser, BrowserContext, sync_playwright

_VIEWPORT = {"width": 1440, "height": 900}


def _kbps_to_bps(kbps: float) -> float:
    # CDP wants bytes/sec; <=0 means "no throttling".
    return (kbps * 1000 / 8) if kbps and kbps > 0 else -1


class BrowserWorker:
    """Owns one Chromium. Call .context(server) to get a configured context."""

    def __init__(self):
        self._pw = None
        self._browser: Browser | None = None

    def __enter__(self) -> "BrowserWorker":
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            args=["--disable-dev-shm-usage", "--no-sandbox"]
        )
        return self

    def __exit__(self, *exc):
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._pw:
                self._pw.stop()

    def context(self, server: dict) -> "ServerContext":
        kwargs: dict = {"viewport": _VIEWPORT, "ignore_https_errors": True}
        if server.get("auth"):
            kwargs["http_credentials"] = {
                "username": server["auth"]["username"],
                "password": server["auth"].get("password", ""),
            }
        ctx = self._browser.new_context(**kwargs)
        return ServerContext(ctx, server)


class ServerContext:
    def __init__(self, ctx: BrowserContext, server: dict):
        self.ctx = ctx
        self.server = server
        self._apply_throttle()

    def _apply_throttle(self):
        t = self.server.get("throttle") or {}
        down = _kbps_to_bps(t.get("download_kbps", 0))
        up = _kbps_to_bps(t.get("upload_kbps", 0))
        lat = float(t.get("latency_ms", 0) or 0)
        if down <= 0 and lat <= 0:
            return  # no shaping requested
        # CDP session is bound to a page; open a throwaway page to arm it, and
        # arm it again for every real page via new_page hook.
        self._cdp_conditions = {
            "offline": False,
            "downloadThroughput": down if down > 0 else -1,
            "uploadThroughput": up if up > 0 else -1,
            "latency": lat,
        }
        self.ctx.on("page", self._arm_page)

    def _arm_page(self, page):
        try:
            cdp = self.ctx.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", self._cdp_conditions)
        except Exception:
            pass  # throttling is best-effort; never fail a capture over it

    def new_page(self):
        page = self.ctx.new_page()
        if getattr(self, "_cdp_conditions", None):
            self._arm_page(page)
        return page

    def close(self):
        try:
            self.ctx.close()
        except Exception:
            pass
