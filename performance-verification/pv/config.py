"""Config loading + validation. Every runtime knob comes from config.yaml."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
# config.local.yaml (git-ignored, holds real credentials) wins over the committed template
DEFAULT_CONFIG_PATH = Path(os.environ["PV_CONFIG"]) if os.environ.get("PV_CONFIG") else (ROOT / "config.local.yaml" if (ROOT / "config.local.yaml").exists() else ROOT / "config.yaml")

# CDP network-condition presets: (download kbps, upload kbps, latency ms)
THROTTLE_PRESETS: dict[str, tuple[float, float, float]] = {
    "none": (0, 0, 0),          # 0 download => CDP treats as "no throttling"
    "dsl": (2000, 1000, 5),
    "cable": (5000, 1000, 28),
    "4g": (9000, 9000, 85),
    "3g": (1600, 750, 150),
    "slow-3g": (400, 400, 400),
}


class ConfigError(RuntimeError):
    pass


def _require(d: dict, key: str, ctx: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise ConfigError(f"config: missing required key '{ctx}{key}'")
    return d[key]


def _resolve_throttle(block: dict | None, fallback: dict | None) -> dict:
    block = block or fallback or {"preset": "none"}
    if "label" in block and "download_kbps" in block:
        return dict(block)  # already resolved (came in as a fallback)
    if "preset" in block and block["preset"]:
        preset = str(block["preset"]).lower()
        if preset not in THROTTLE_PRESETS:
            raise ConfigError(
                f"config: unknown throttle preset '{preset}' "
                f"(known: {', '.join(THROTTLE_PRESETS)})"
            )
        down, up, lat = THROTTLE_PRESETS[preset]
        return {"download_kbps": down, "upload_kbps": up, "latency_ms": lat, "label": preset}
    down = float(block.get("download_kbps", 0) or 0)
    up = float(block.get("upload_kbps", 0) or 0)
    lat = float(block.get("latency_ms", 0) or 0)
    label = "none" if down == 0 else f"{down:.0f}/{up:.0f}kbps {lat:.0f}ms"
    return {"download_kbps": down, "upload_kbps": up, "latency_ms": lat, "label": label}


def _resolve_server(raw: dict, name_key: str, default_solr: str, throttle_fallback: dict) -> dict:
    url = str(_require(raw, "url", f"servers.{name_key}.")).rstrip("/") + "/"
    auth = raw.get("auth") or None
    if auth is not None:
        if not auth.get("username"):
            raise ConfigError(f"config: servers.{name_key}.auth needs a username")
        auth = {"username": auth["username"], "password": auth.get("password", "")}
    return {
        "key": name_key,
        "name": raw.get("name", name_key),
        "url": url,
        "auth": auth,
        "solr_path": "/" + str(raw.get("solr_path", default_solr)).strip("/"),
        "throttle": _resolve_throttle(raw.get("throttle"), throttle_fallback),
    }


class Config:
    def __init__(self, data: dict):
        self.raw = data
        self.mongo_uri: str = _require(data, "mongo_uri", "")
        self.mongo_db: str = data.get("mongo_db", "emlo_perf_verification")

        servers = _require(data, "servers", "")
        harvest = data.get("harvest", {})
        default_solr = str(harvest.get("solr_path", "/solr")).strip("/")
        throttle_fallback = _resolve_throttle(data.get("throttle"), None)

        self.server_a = _resolve_server(
            _require(servers, "a", "servers."), "a", default_solr, throttle_fallback
        )
        self.server_b = _resolve_server(
            _require(servers, "b", "servers."), "b", default_solr, throttle_fallback
        )

        run = data.get("run", {})
        self.profiles: dict = run.get("profiles", {})
        if not self.profiles:
            raise ConfigError("config: run.profiles is empty")
        self.samples_per_case = int(run.get("samples_per_case", 5))
        self.workers = max(1, int(run.get("workers", 4)))
        self.max_concurrent_runs = max(1, int(run.get("max_concurrent_runs", 1)))
        self.page_timeout_s = float(run.get("page_timeout_s", 45))
        self.settle_wait_s = float(run.get("settle_wait_s", 2.5))
        # how long to wait for the content region to stop showing "Loading…"
        self.content_ready_timeout_s = float(run.get("content_ready_timeout_s", 30))
        self.screenshots = str(run.get("screenshots", "always")).lower()
        self.screenshot_full_page = bool(run.get("screenshot_full_page", True))
        self.screenshot_max_height_px = int(run.get("screenshot_max_height_px", 20000))
        self.screenshot_max_width = int(run.get("screenshot_max_width", 1000))
        self.screenshot_jpeg_quality = int(run.get("screenshot_jpeg_quality", 62))

        cmp = data.get("compare", {})
        self.timing_regression_pct = float(cmp.get("timing_regression_pct", 15))
        self.timing_regression_ms = float(cmp.get("timing_regression_ms", 100))
        self.sibling_run_buckets = list(cmp.get("sibling_run_buckets", [1, 2, 5, 20, 100]))
        self.pixel_diff_pct = float(cmp.get("pixel_diff_pct", 2.0))

        self.harvest_cores = list(harvest.get("cores", []))
        self.candidates_per_core = int(harvest.get("candidates_per_core", 400))
        self.seed_values: dict = harvest.get("seed_values", {})

        web = data.get("web", {})
        self.web_host = web.get("host", "127.0.0.1")
        self.web_port = int(web.get("port", 8900))
        self.page_size = max(5, int(web.get("page_size", 50)))

    def server(self, key: str) -> dict:
        return self.server_a if key == "a" else self.server_b

    def profile(self, name: str) -> dict:
        if name not in self.profiles:
            raise ConfigError(
                f"unknown run profile '{name}' (known: {', '.join(self.profiles)})"
            )
        return self.profiles[name]

    def public_snapshot(self) -> dict:
        """Config as stored on a run doc — passwords redacted."""
        snap = copy.deepcopy(
            {
                "servers": {"a": self.server_a, "b": self.server_b},
                "run": self.raw.get("run", {}),
                "compare": self.raw.get("compare", {}),
            }
        )
        for s in snap["servers"].values():
            if s.get("auth"):
                s["auth"] = {"username": s["auth"]["username"], "password": "***"}
        return snap


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    with open(p) as fh:
        data = yaml.safe_load(fh) or {}
    return Config(data)
