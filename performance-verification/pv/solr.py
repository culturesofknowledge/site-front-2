"""Tiny Solr client over the app's `<host>/solr` proxy (stdlib only)."""
from __future__ import annotations

import base64
import json
import urllib.parse
import urllib.request

TYPE_TO_CORE = {
    "person": "people",
    "location": "locations",
    "work": "works",
    "repository": "institutions",
    "image": "images",
    "manifestation": "manifestations",
    "comment": "comments",
    "resource": "resources",
}
CORE_TO_TYPE = {v: k for k, v in TYPE_TO_CORE.items()}


# Some deployments' WAF blocks the default "Python-urllib/*" UA.
_UA = "Mozilla/5.0 (compatible; emlo-perf-verify/1.0)"


def _headers(server: dict) -> dict:
    h = {"Accept": "application/json", "User-Agent": server.get("user_agent") or _UA}
    if server.get("auth"):
        raw = f"{server['auth']['username']}:{server['auth'].get('password', '')}"
        h["Authorization"] = "Basic " + base64.b64encode(raw.encode()).decode("ascii")
    return h


def select(server: dict, core: str, params: dict, *, timeout: float = 30.0) -> dict:
    base = server["url"].rstrip("/") + server["solr_path"] + f"/{core}/select"
    q = urllib.parse.urlencode({**params, "wt": "json"}, doseq=True)
    req = urllib.request.Request(f"{base}?{q}", headers=_headers(server))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def docs(server: dict, core: str, params: dict, **kw) -> list[dict]:
    return select(server, core, params, **kw).get("response", {}).get("docs", [])


def num_found(server: dict, core: str, query: str, **kw) -> int:
    r = select(server, core, {"q": query, "rows": 0}, **kw)
    return int(r.get("response", {}).get("numFound", 0))


def exists(server: dict, core: str, uuid: str, **kw) -> bool:
    try:
        return num_found(server, core, f'uuid:"{uuid}"', **kw) > 0
    except Exception:
        return False


def existing(server: dict, core: str, uuids: list[str], batch: int = 100, **kw) -> set[str]:
    """Which of `uuids` exist on `server` — one query per `batch` ids."""
    found: set[str] = set()
    for i in range(0, len(uuids), batch):
        chunk = uuids[i:i + batch]
        q = "uuid:(" + " OR ".join(f'"{u}"' for u in chunk) + ")"
        try:
            found |= {d["uuid"] for d in docs(server, core, {"q": q, "fl": "uuid", "rows": len(chunk)}, **kw)}
        except Exception:
            found |= {u for u in chunk if exists(server, core, u)}
    return found


def facet_values(server: dict, core: str, field: str, limit: int = 12, **kw) -> list[str]:
    try:
        r = select(server, core, {"q": "*:*", "rows": 0, "facet": "true",
                                  "facet.field": field, "facet.limit": limit,
                                  "facet.mincount": 1}, **kw)
        raw = r.get("facet_counts", {}).get("facet_fields", {}).get(field, [])
        return [raw[i] for i in range(0, len(raw), 2) if isinstance(raw[i], str)]
    except Exception:
        return []
