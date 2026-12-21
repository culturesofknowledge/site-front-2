"""Classify a content-text difference as DATA (expected, servers hold different
records) or SUSPICIOUS (looks like a template / label / behaviour change)."""
from __future__ import annotations

import re

DATA = "DATA"
SUSPICIOUS = "SUSPICIOUS"

_NUM = re.compile(r"^\s*[\d,\.]+\s*$")
_HAS_DIGIT = re.compile(r"\d")
_DATE = re.compile(r"\b(\d{1,2}\s+)?(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|"
                    r"January|February|March|April|June|July|August|September|October|"
                    r"November|December)\b", re.I)
_YEAR = re.compile(r"\b1[0-9]{3}\b")
_PROPER = re.compile(r"^[\W\d]*[A-Z][a-z]+(?:[ ,.'\-][A-Z]?[a-z]+)*[\W\d]*$")
_RESULT_COUNT = re.compile(r"(result|of|showing|found)\s+[\d,]+", re.I)

# Phrases that are template chrome — a change here is a real behaviour change.
_TEMPLATE_MARKERS = (
    "no results", "modify your search", "modify search", "back to results",
    "back to browse", "display associated letters", "select up to", "show unknown",
    "separate charts", "stack bars", "split bars", "full screen",
    "catalogue statistics", "letters written", "letters received",
    "letters mentioning", "collection overview", "repositories & versions",
    "where found", "further details", "brief details", "type of record",
    "editing interface", "sorry, this record has not been found",
)


def _looks_like_data(a: str, b: str) -> bool:
    a, b = a.strip(), b.strip()
    if not a or not b:
        return False
    if _NUM.match(a) and _NUM.match(b):
        return True
    if _RESULT_COUNT.search(a) and _RESULT_COUNT.search(b):
        return True
    if _DATE.search(a) and _DATE.search(b):
        return True
    if _YEAR.search(a) and _YEAR.search(b):
        return True
    if _PROPER.match(a) and _PROPER.match(b):
        return True
    # same words, different trailing count e.g. "Letters (12)" vs "Letters (9)"
    if re.sub(r"\d+", "#", a) == re.sub(r"\d+", "#", b) and _HAS_DIGIT.search(a):
        return True
    return False


def classify_line_change(a_line: str, b_line: str, *, page_kind: str) -> str:
    lo = (a_line + " " + b_line).lower()
    if any(m in lo for m in _TEMPLATE_MARKERS):
        return SUSPICIOUS
    if _looks_like_data(a_line, b_line):
        return DATA
    # For browse/search the row set legitimately differs -> default DATA.
    if page_kind in ("browse", "search"):
        return DATA
    # Profile pages address the same record on both servers: an unexplained text
    # change is worth a human look.
    return SUSPICIOUS


def classify_presence(line: str, *, side: str, page_kind: str) -> str:
    """A line present on only one server."""
    lo = line.lower()
    if any(m in lo for m in _TEMPLATE_MARKERS):
        return SUSPICIOUS
    if page_kind in ("browse", "search"):
        return DATA
    if _PROPER.match(line.strip()) or _HAS_DIGIT.search(line):
        return DATA
    return SUSPICIOUS
