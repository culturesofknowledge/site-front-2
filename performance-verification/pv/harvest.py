"""Build the `corpus` collection from server A's Solr, intersected with server B.

Produces test cases of four kinds:
  static   — fixed pages
  browse   — every /browse/<coll> + every letter
  search   — the advanced/quick query matrix (values seeded + harvested from facets)
  profile  — real record ids that exist on BOTH servers, tagged (large/minimal/…)
"""
from __future__ import annotations

import unicodedata

from . import corpus_spec, solr
from .db import db, now_utc

# per-core: (name field, list of "magnitude" count fields)
_CORE_META = {
    "people": ("foaf_name", ["ox_totalWorksByAgent", "ox_totalWorksAddressedToAgent",
                             "ox_totalWorksMentioningAgent"]),
    "locations": ("browse", ["ox_totalWorksSentFromPlace", "ox_totalWorksSentToPlace",
                             "ox_totalWorksMentioningPlace"]),
    "institutions": ("browse", ["ox_totalDocsInRepository"]),
    "works": ("dcterms_description", []),
    "images": ("dcterms_source", []),
    "manifestations": ("dcterms_type", []),
    "comments": ("bibo_Note", []),
    "resources": ("ox_titleOfResource", []),
}


def _is_unicode(s) -> bool:
    if not isinstance(s, str):
        return False
    return any(ord(c) > 127 and unicodedata.category(c)[0] == "L" for c in s)


def _num(doc, field) -> int:
    v = doc.get(field)
    if isinstance(v, list):
        v = v[0] if v else 0
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _tags_for(core: str, doc: dict) -> list[str]:
    ptype = solr.CORE_TO_TYPE[core]
    tags = ["profile", ptype]
    name_field, count_fields = _CORE_META[core]

    magnitude = max((_num(doc, f) for f in count_fields), default=0)
    if count_fields:
        tags.append("large" if magnitude >= 200 else "minimal" if magnitude <= 1 else "medium")

    if core == "people" and str(doc.get("ox_isOrganisation")).lower() == "true":
        tags.append("organization")
    if core == "works":
        if doc.get("frbr_Manifestation-manifestation"):
            tags.append("has-manifestation")
        if doc.get("frbr_creatorOf-work") or doc.get("mail_recipientOf-work"):
            tags.append("has-people")
    if doc.get("ox_isAnnotatedBy-comment"):
        tags.append("has-comment")
    if doc.get("rdfs_seeAlso-resource"):
        tags.append("has-resource")
    if _is_unicode(doc.get(name_field)):
        tags.append("unicode")
    if "large" not in tags and "medium" not in tags:
        tags.append("random")
    return tags


def _upsert(case: dict):
    case = dict(case)
    case.setdefault("letter", "")
    case.setdefault("tags", [])
    case["path"] = case["path"].lstrip("/")
    case["harvested_at"] = now_utc()
    db().corpus.update_one({"path": case["path"]}, {"$set": case}, upsert=True)


def _harvest_facets(server_a) -> dict:
    out = {"catalogue": solr.facet_values(server_a, "works", "cito_Catalog", 8),
           "language": solr.facet_values(server_a, "works", "dcterms_language", 6)}
    for f in ("author_sort", "recipient_sort", "origin_sort", "destination_sort"):
        out[f] = [v for v in solr.facet_values(server_a, "works", f, 6) if v and len(v) < 60]
    return out


def _harvest_profiles(server_a, server_b, per_core: int, log) -> int:
    n = 0
    for core, (name_field, count_fields) in _CORE_META.items():
        ptype = solr.CORE_TO_TYPE[core]
        fl = ",".join(["uuid", name_field, "ox_isOrganisation",
                       "frbr_Manifestation-manifestation", "frbr_creatorOf-work",
                       "mail_recipientOf-work", "ox_isAnnotatedBy-comment",
                       "rdfs_seeAlso-resource"] + count_fields)
        picked: list[dict] = []

        # a spread: some "biggest" (best-effort; some count fields aren't sortable),
        # some by a magnitude query, plus a plain scan.
        if count_fields:
            try:
                picked += solr.docs(server_a, core, {
                    "q": "*:*", "rows": max(4, per_core // 4), "fl": fl,
                    "sort": f"{count_fields[0]} desc"})
            except Exception:
                try:
                    picked += solr.docs(server_a, core, {
                        "q": f"{count_fields[0]}:[200 TO *]", "rows": max(4, per_core // 4),
                        "fl": fl})
                except Exception:
                    pass
        try:
            picked += solr.docs(server_a, core, {"q": "*:*", "rows": per_core, "fl": fl,
                                                 "sort": "uuid asc"})
        except Exception as exc:
            log(f"  [{ptype}] solr error on A: {exc}")
            if not picked:
                continue

        seen = set()
        kept = 0
        on_b = solr.existing(server_b, core, [d["uuid"] for d in picked if d.get("uuid")])
        for doc in picked:
            uuid = doc.get("uuid")
            if not uuid or uuid in seen:
                continue
            seen.add(uuid)
            if uuid not in on_b:
                continue
            _upsert({
                "kind": "profile", "path": f"profile/{ptype}/{uuid}", "type": ptype,
                "uuid": uuid, "tags": _tags_for(core, doc),
                "note": f"{ptype} profile",
                "exists_on": {"a": True, "b": True},
            })
            kept += 1
            n += 1
            if kept >= per_core:
                break
        log(f"  [{ptype}] {kept} ids in A∩B (of {len(seen)} candidates)")
    return n


def harvest(cfg, *, log=print) -> dict:
    a, b = cfg.server_a, cfg.server_b
    log(f"harvesting corpus  A={a['url']}  B={b['url']}")

    for c in corpus_spec.static_cases():
        _upsert(c)
    log(f"  static: {len(corpus_spec.static_cases())}")

    bc = corpus_spec.browse_cases()
    for c in bc:
        _upsert(c)
    log(f"  browse: {len(bc)}")

    log("  reading facet values from A …")
    facets = _harvest_facets(a)
    matrix = corpus_spec.search_matrix(cfg.seed_values, facets)
    matrix += corpus_spec.complex_search_cases(cfg.seed_values)
    for c in matrix:
        _upsert(c)
    # pagination against a broad query
    for c in corpus_spec.pagination_cases("forms/advanced?object_type=work", [0, 50, 500]):
        _upsert(c)
    log(f"  search matrix: {len(matrix)} (+pagination)")

    log("  harvesting profile ids (checking A∩B) …")
    nprof = _harvest_profiles(a, b, cfg.candidates_per_core, log)
    log(f"  profiles: {nprof}")

    total = db().corpus.count_documents({})
    by_kind = {
        k: db().corpus.count_documents({"kind": k})
        for k in ("static", "browse", "search", "profile")
    }
    log(f"done. corpus size: {total}  {by_kind}")
    return {"total": total, "by_kind": by_kind}
