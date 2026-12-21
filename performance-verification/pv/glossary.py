"""Plain-language definitions for every verdict, metric and concept the UI shows.

Single source of truth. Templates render their labels and tooltips from here,
and the /guide page is generated entirely from it. The house style is:

    friendly label first  →  technical term in brackets  →  one plain sentence

so someone who has never heard of "TTFB" or "median" can still read a run.
"""
from __future__ import annotations

# ── verdicts ─────────────────────────────────────────────────────────────
# tone drives colour: ok (green) | info (blue) | warn (amber) | bad (red)
VERDICTS: dict[str, dict] = {
    "PASS": {
        "label": "Match",
        "term": "PASS",
        "tone": "ok",
        "short": "Both versions render the same page.",
        "long": "The page structure is identical, the screenshots line up, and "
                "neither server reported an error. There is nothing to look at.",
        "action": "No action needed.",
    },
    "DATA_ONLY": {
        "label": "Only the data differs",
        "term": "DATA_ONLY",
        "tone": "info",
        "short": "Same page — it just contains different records.",
        "long": "The layout is the same on both servers. The only text that "
                "changed is content that depends on which records each server "
                "holds: row counts, names, dates. This is expected whenever the "
                "reference and the candidate are not pointed at the same "
                "database.",
        "action": "Usually fine. Skim the differences to confirm they really are "
                  "just data.",
    },
    "SUSPICIOUS": {
        "label": "Worth a look",
        "term": "SUSPICIOUS",
        "tone": "warn",
        "short": "Same layout, but some wording or a warning changed.",
        "long": "The page is built the same way on both servers, but a heading, "
                "button, label or column title reads differently between them, "
                "or one server logged a browser warning. It does not look like "
                "an ordinary data difference, so a person should confirm it is "
                "harmless.",
        "action": "Open the case and read the highlighted text differences.",
    },
    "ONE_SIDED": {
        "label": "Broken on one side",
        "term": "ONE_SIDED",
        "tone": "warn",
        "short": "An error or a stuck page happened on exactly one server.",
        "long": "One server threw a JavaScript error, returned a bad HTTP "
                "status, or never finished loading, while the other was clean. "
                "The result is shown red when the new version (candidate) is the "
                "broken side, and green when the candidate is the side that "
                "works.",
        "action": "If the candidate is the broken side, this is a regression — "
                  "investigate before releasing.",
    },
    "LAYOUT_DIFF": {
        "label": "The page itself changed",
        "term": "LAYOUT_DIFF",
        "tone": "bad",
        "short": "The structure or the appearance is genuinely different.",
        "long": "Either the structure check found a real change (a section, "
                "class or link pattern was added, removed or moved), or — on a "
                "page that shows the same record on both servers — the "
                "screenshots differ by more than the allowed amount. This points "
                "to a real template, CSS or JavaScript change.",
        "action": "Confirm the change was intended. Check the screenshot diff "
                  "and the structure diff on the case page.",
    },
    "ERROR": {
        "label": "Couldn't compare",
        "term": "ERROR",
        "tone": "bad",
        "short": "Both servers failed, or the page could not be measured.",
        "long": "Neither side produced something usable — both pages failed to "
                "load or render, or both stayed stuck on “Loading…”. "
                "There is nothing reliable to compare.",
        "action": "Re-run the case. If it keeps failing, open both URLs by hand.",
    },
}

VERDICT_ORDER = ["LAYOUT_DIFF", "ERROR", "ONE_SIDED", "SUSPICIOUS", "DATA_ONLY", "PASS"]
VERDICT_CLASS = {code: v["tone"] for code, v in VERDICTS.items()}


# ── metrics shown in the timing / weight tables ─────────────────────────
METRICS: dict[str, dict] = {
    "ttfb": {
        "label": "Server response time",
        "term": "TTFB · time to first byte",
        "unit": "ms",
        "definition": "The wait between asking for the page and the first byte "
                      "of the reply arriving. Mostly reflects how quickly the "
                      "server builds the page.",
    },
    "fcp": {
        "label": "First thing on screen",
        "term": "FCP · first contentful paint",
        "unit": "ms",
        "definition": "Time until the browser paints the first real content "
                      "— text or an image — instead of a blank page.",
    },
    "dcl": {
        "label": "HTML ready",
        "term": "DCL · DOMContentLoaded",
        "unit": "ms",
        "definition": "Time until the page's HTML has been fully read and its "
                      "scripts have run. Images and late-loading data may still "
                      "be on their way.",
    },
    "load": {
        "label": "Everything downloaded",
        "term": "load event",
        "unit": "ms",
        "definition": "Time until every file the initial page asked for — "
                      "images, stylesheets, scripts — has finished "
                      "downloading.",
    },
    "settle_ms": {
        "label": "Page finished settling",
        "term": "settle time",
        "unit": "ms",
        "definition": "Time until the network went quiet and the main content "
                      "area stopped showing “Loading…”. This is the "
                      "closest number to “the page is actually usable”, "
                      "but it includes time spent fetching data, so it moves "
                      "around with how much data a server holds.",
    },
    "requests": {
        "label": "Number of requests",
        "term": "HTTP requests",
        "unit": "",
        "definition": "How many separate files and back-end calls the page "
                      "made. Fewer is usually better. This barely depends on how "
                      "much data each server holds, which makes it one of the "
                      "most trustworthy numbers on the page.",
    },
    "bytes_kb": {
        "label": "Page weight",
        "term": "bytes transferred · KB",
        "unit": "KB",
        "definition": "The total download size of the page and everything it "
                      "pulls in, in kilobytes (1 KB = 1024 bytes). Like the "
                      "request count, it hardly depends on the data, so it is a "
                      "reliable way to compare the two versions.",
    },
    "dom_nodes": {
        "label": "Elements on the page",
        "term": "DOM nodes",
        "unit": "",
        "definition": "How many HTML elements the finished page contains. A big "
                      "jump usually means a template change or a much larger "
                      "result set.",
    },
}

WEIGHT_METRICS = ["requests", "bytes_kb", "dom_nodes"]
TIMING_METRICS = ["ttfb", "fcp", "dcl", "load", "settle_ms"]


# ── general concepts ────────────────────────────────────────────────────
CONCEPTS: list[dict] = [
    {
        "key": "reference_candidate",
        "label": "Reference and candidate",
        "term": "server A / server B",
        "definition": "The reference (A) is the known-good version, usually "
                      "production. The candidate (B) is the version being "
                      "checked, usually a branch or a staging deployment. Every "
                      "difference in this tool is written as “what changed "
                      "going from the reference to the candidate”.",
    },
    {
        "key": "median",
        "label": "Typical value",
        "term": "median",
        "definition": "Each page is loaded several times. The typical value is "
                      "the middle measurement once they are sorted — half "
                      "the loads were faster, half were slower. We use it "
                      "instead of the average because a single slow outlier "
                      "cannot drag it around.",
    },
    {
        "key": "delta",
        "label": "Change",
        "term": "Δ · delta · B−A",
        "definition": "Every comparison is the candidate minus the reference. A "
                      "positive number means the candidate is bigger or slower; "
                      "a negative number means it is smaller or faster. The "
                      "percentage is that change measured against the reference.",
    },
    {
        "key": "samples",
        "label": "Samples per page",
        "term": "samples_per_case",
        "definition": "How many times each page is loaded on each server, "
                      "alternating between them so a passing slowdown hits both "
                      "sides evenly. More samples give a steadier typical value.",
    },
    {
        "key": "same_record",
        "label": "Same record vs different data",
        "term": "same_data",
        "definition": "On profile and static pages both servers show the same "
                      "item, so any visible difference is real. On browse and "
                      "search pages each server returns its own rows, so text "
                      "differences there are expected and are set aside as data.",
    },
    {
        "key": "structural",
        "label": "Structure check",
        "term": "structural / DOM fingerprint",
        "definition": "A summary of the page's shape — its tags, classes, "
                      "IDs and link patterns — with every piece of text and "
                      "every number stripped out. If two pages share the same "
                      "fingerprint they are built the same way, even when they "
                      "show completely different data.",
    },
    {
        "key": "pixel",
        "label": "Screenshot check",
        "term": "pixel diff",
        "definition": "A full-page screenshot from each server is laid on top of "
                      "the other and the share of pixels that disagree is "
                      "measured. On same-record pages, anything above the "
                      "threshold counts as a visual change.",
    },
    {
        "key": "worse_server",
        "label": "Which side is worse",
        "term": "worse_server",
        "definition": "For a one-sided problem, the server that has the problem. "
                      "Red means the candidate regressed. Green means the "
                      "problem is on the reference and the candidate is actually "
                      "the clean side.",
    },
    {
        "key": "content_diff",
        "label": "Text differences: data vs suspicious",
        "term": "DATA / SUSPICIOUS",
        "definition": "Every line of visible text that differs is sorted "
                      "automatically. Names, dates, counts and different result "
                      "rows are marked data and folded away. A changed heading, "
                      "button, label or piece of page furniture is marked "
                      "suspicious and shown.",
    },
    {
        "key": "invariants",
        "label": "Sanity checks",
        "term": "invariants",
        "definition": "Things that should be true on every page regardless of "
                      "the data: no JavaScript errors, no HTTP error status, the "
                      "content area actually finished loading, a profile page "
                      "has its Short URL block, and so on.",
    },
    {
        "key": "api_calls",
        "label": "Data and search calls",
        "term": "API / Solr calls",
        "definition": "The back-end search and data requests the page fired "
                      "(Solr queries, results, statistics). A different count "
                      "between the two versions often explains a gap in timing "
                      "or in the request count.",
    },
    {
        "key": "throttle",
        "label": "Simulated network speed",
        "term": "throttle",
        "definition": "Both servers are loaded through the same simulated "
                      "connection speed so the timings can be compared fairly. "
                      "The setting in use is shown in the header.",
    },
    {
        "key": "content_ready",
        "label": "“Loading…” never cleared",
        "term": "content ready",
        "definition": "The harness waits for the main content area to stop "
                      "showing its loading placeholders. If it never does within "
                      "the wait window the page is flagged, and the screenshot "
                      "below it shows that half-loaded state.",
    },
]

CONCEPTS_BY_KEY = {c["key"]: c for c in CONCEPTS}


# ── helpers used by templates ──────────────────────────────────────────
def metric(key: str) -> dict:
    return METRICS.get(key, {"label": key, "term": "", "unit": "", "definition": ""})


def verdict(code: str) -> dict:
    return VERDICTS.get(
        code,
        {"label": code or "—", "term": code or "", "tone": "mut",
         "short": "", "long": "", "action": ""},
    )


def concept(key: str) -> dict:
    return CONCEPTS_BY_KEY.get(key, {"label": key, "term": "", "definition": ""})
