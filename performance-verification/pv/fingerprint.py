"""Structural fingerprint of a rendered DOM fragment.

Everything data-bearing (text, values, uuids, counts) is thrown away; what
remains is the *shape* of the page: tags, class/id skeleton, link URL patterns,
nesting, and sibling-run counts bucketed so that "41,315 rows" and "40,980 rows"
produce the same fingerprint. A fingerprint mismatch therefore means a real
template / JS layout change, not a data difference.
"""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser

from . import normalize

VOID = {"br", "hr", "img", "input", "meta", "link", "source", "area", "col", "embed", "wbr"}
SKIP_SUBTREE = {"script", "style", "noscript", "template"}
# svg internals & map tiles are noisy; represent the container, drop the guts
COLLAPSE_SUBTREE = {"svg", "canvas"}

_HEXish = re.compile(r"[0-9a-f]{6,}", re.I)
_DIGITS = re.compile(r"\d+")
_UUID = normalize.UUID_RE


def _mask_token(tok: str) -> str:
    tok = _UUID.sub("~", tok)
    tok = _HEXish.sub("~", tok)
    tok = _DIGITS.sub("#", tok)
    return tok


def _mask_classes(value: str) -> list[str]:
    toks = [t for t in (value or "").split() if t]
    # keep only structurally-meaningful classes; mask dynamic fragments
    out = sorted({_mask_token(t) for t in toks})
    return out


class _Node:
    __slots__ = ("tag", "cls", "hid", "link", "has_text", "children")

    def __init__(self, tag):
        self.tag = tag
        self.cls: list[str] = []
        self.hid = ""
        self.link = ""
        self.has_text = False
        self.children: list[_Node] = []

    def sig(self) -> str:
        parts = [self.tag]
        if self.cls:
            parts.append("." + ".".join(self.cls))
        if self.hid:
            parts.append("#" + self.hid)
        if self.link:
            parts.append("→" + self.link)
        if self.has_text:
            parts.append("¶")
        return "".join(parts)


class _TreeBuilder(HTMLParser):
    def __init__(self, server_a, server_b):
        super().__init__(convert_charrefs=True)
        self.root = _Node("«root»")
        self.stack = [self.root]
        self._skip_depth = 0
        self._collapse_depth = 0
        self._a, self._b = server_a, server_b

    def handle_starttag(self, tag, attrs):
        if self._skip_depth or self._collapse_depth:
            if tag not in VOID:
                if self._skip_depth:
                    self._skip_depth += 1
                else:
                    self._collapse_depth += 1
            return
        if tag in SKIP_SUBTREE:
            self._skip_depth = 1
            return
        node = _Node(tag)
        ad = dict(attrs)
        node.cls = _mask_classes(ad.get("class", ""))
        if ad.get("id"):
            node.hid = _mask_token(ad["id"])
        href = ad.get("href") or ad.get("src") or ""
        if href and not href.startswith(("data:", "#", "javascript:")):
            node.link = normalize.url_pattern(href, self._a, self._b)
        self.stack[-1].children.append(node)
        if tag in COLLAPSE_SUBTREE:
            self._collapse_depth = 1
            self.stack.append(node)
        elif tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if self._skip_depth:
            self._skip_depth -= 1
            return
        if self._collapse_depth:
            self._collapse_depth -= 1
            if self._collapse_depth == 0 and len(self.stack) > 1:
                self.stack.pop()
            return
        if tag in VOID:
            return
        if len(self.stack) > 1:
            self.stack.pop()

    def handle_data(self, data):
        if self._skip_depth or self._collapse_depth:
            return
        if data and data.strip():
            self.stack[-1].has_text = True


def _bucket(n: int, edges: list[int]) -> str:
    prev = 0
    for e in edges:
        if n <= e:
            return f"{prev + 1}-{e}" if e != prev + 1 else str(e)
        prev = e
    return f"{edges[-1]}+"


def _emit(node: _Node, lines: list[str], depth: int, buckets: list[int]):
    # collapse consecutive identical-signature siblings into runs
    kids = node.children
    i = 0
    while i < len(kids):
        j = i
        sig = kids[i].sig()
        while j + 1 < len(kids) and kids[j + 1].sig() == sig and not kids[j + 1].children and not kids[i].children:
            j += 1
        run = j - i + 1
        indent = "  " * depth
        if run > 1:
            lines.append(f"{indent}{sig} ×{_bucket(run, buckets)}")
        else:
            lines.append(f"{indent}{sig}")
            _emit(kids[i], lines, depth + 1, buckets)
        i = j + 1


def structure_lines(html: str, server_a: dict, server_b: dict, buckets: list[int]) -> list[str]:
    tb = _TreeBuilder(server_a, server_b)
    try:
        tb.feed(normalize.html_for_fingerprint(html or ""))
    except Exception:
        pass
    lines: list[str] = []
    _emit(tb.root, lines, 0, buckets)
    return lines


def fingerprint(html: str, server_a: dict, server_b: dict, buckets: list[int]) -> tuple[str, list[str]]:
    lines = structure_lines(html, server_a, server_b, buckets)
    digest = hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()
    return digest, lines


# ── data-independent re-check for list pages (browse / search results) ────
# When A and B hold different records, the row sequence of a results table
# differs (rows inserted / removed, and per-row cells filled or empty), so the
# fingerprint above flags it even though the template is identical. Here every
# table body is reduced to its distinct ROW TEMPLATES — the row's own signature
# plus its cells' signatures, cell contents dropped — so only a change in the
# table's shape (columns added / removed / re-classed) or in the page skeleton
# around it registers.

def _row_template(tr: _Node) -> _Node:
    t = _Node(tr.tag)
    t.cls, t.hid = tr.cls, tr.hid
    for td in tr.children:
        c = _Node(td.tag)
        c.cls, c.hid = td.cls, td.hid
        t.children.append(c)
    return t


def _templatize(node: _Node):
    rows = [k for k in node.children if k.tag == "tr"]
    if node.tag in ("tbody", "table") and rows:
        width = max(len(r.children) for r in rows)
        if len(rows) > 1 and len(rows[-1].children) < width:  # stored HTML is capped; last row may be cut
            rows = rows[:-1]
        seen: dict = {}
        for r in rows:
            t = _row_template(r)
            seen.setdefault(t.sig() + "|" + ",".join(c.sig() for c in t.children), t)
        others = [k for k in node.children if k.tag != "tr"]
        node.children = others + [seen[k] for k in sorted(seen)]
        return
    for k in node.children:
        _templatize(k)


def template_lines(html: str, server_a: dict, server_b: dict, buckets: list[int]) -> list[str]:
    tb = _TreeBuilder(server_a, server_b)
    try:
        tb.feed(normalize.html_for_fingerprint(html or ""))
    except Exception:
        pass
    _templatize(tb.root)
    lines: list[str] = []
    _emit(tb.root, lines, 0, buckets)
    return lines
