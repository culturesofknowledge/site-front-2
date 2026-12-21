"""Strip server-identity and volatile noise so A and B are comparable."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
LONGNUM_RE = re.compile(r"\b\d{3,}\b")
WS_RE = re.compile(r"[ \t ]+")
MULTINL_RE = re.compile(r"\n\s*\n+")


def _hosts(server_a: dict, server_b: dict) -> list[str]:
    out = []
    for s in (server_a, server_b):
        u = urlsplit(s["url"])
        out.append(f"{u.scheme}://{u.netloc}")
        out.append(u.netloc)
    # localhost variants that appear in Solr-stored uris ("http://localhost/person/..")
    out += ["http://localhost", "https://localhost", "http://localhost:5002",
            "http://localhost:5000", "http://127.0.0.1:5002"]
    return sorted(set(out), key=len, reverse=True)


def text(raw: str, server_a: dict, server_b: dict) -> str:
    """Normalize an innerText blob for cross-server comparison."""
    if not raw:
        return ""
    t = raw
    for h in _hosts(server_a, server_b):
        t = t.replace(h, "«ORIGIN»")
    # "Alternative urls for this record" block embeds the origin + short-url host
    t = re.sub(
        r"Alternative urls for this record:.*?(?=(Editing interface|Short URL|\Z))",
        "Alternative urls for this record: «NORMALIZED»\n",
        t,
        flags=re.S,
    )
    t = re.sub(r"Short URL:\s*\S+", "Short URL: «NORMALIZED»", t)
    t = WS_RE.sub(" ", t)
    t = MULTINL_RE.sub("\n", t)
    return t.strip()


def url_pattern(href: str, server_a: dict, server_b: dict) -> str:
    """Collapse a URL to its structural shape: /profile/person/{uuid}?start={n}"""
    if not href:
        return ""
    h = href
    for host in _hosts(server_a, server_b):
        h = h.replace(host, "")
    h = UUID_RE.sub("{uuid}", h)
    h = re.sub(r"=\d+", "={n}", h)
    h = LONGNUM_RE.sub("{n}", h)
    return h


def html_for_fingerprint(raw: str) -> str:
    """Light pre-clean of an HTML fragment before structural parsing."""
    if not raw:
        return ""
    # drop inline <script>/<style> bodies (keep tags so structure count is stable)
    raw = re.sub(r"(<script\b[^>]*>).*?(</script>)", r"\1\2", raw, flags=re.S | re.I)
    raw = re.sub(r"(<style\b[^>]*>).*?(</style>)", r"\1\2", raw, flags=re.S | re.I)
    return raw
