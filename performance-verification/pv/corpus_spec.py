"""Declarative specs for the non-profile parts of the corpus:
static pages, browse pages (all letters), and the advanced/quick search matrix.
Profile cases are built by harvest.py from Solr.
"""
from __future__ import annotations

import string
import urllib.parse

BROWSE_COLLECTIONS = ["people", "locations", "organizations", "repositories", "works"]
BROWSE_LETTERS = [""] + list(string.ascii_lowercase) + list(string.digits)

STATIC_PAGES = [
    {"path": "", "note": "home"},
    {"path": "advanced", "note": "advanced search form"},
    {"path": "browse", "note": "browse landing"},
    {"path": "forms/advanced", "note": "results, no query (all works)"},
]

PROFILE_TYPES = ["person", "location", "work", "repository", "image", "manifestation", "comment",
                 "resource"]

SORT_OPTIONS = [
    "date-a", "date-d", "author-a", "author-d", "recipient-a",
    "recipient-d", "origin-a", "origin-d", "destination-a", "destination-d",
]


def _qs(params: dict) -> str:
    return urllib.parse.urlencode(params, doseq=True)


def browse_cases() -> list[dict]:
    out = []
    for coll in BROWSE_COLLECTIONS:
        for letter in BROWSE_LETTERS:
            path = f"browse/{coll}" + (f"?letter={letter}" if letter else "")
            out.append({
                "kind": "browse", "path": path, "type": coll,
                "letter": letter, "tags": ["browse", coll] + (["no-letter"] if not letter else []),
                "note": f"browse {coll}" + (f" letter '{letter}'" if letter else " (all)"),
            })
    return out


def static_cases() -> list[dict]:
    return [{"kind": "static", "path": p["path"], "type": "static",
             "letter": "", "tags": ["static"], "note": p["note"]} for p in STATIC_PAGES]


def search_matrix(seeds: dict, harvested: dict) -> list[dict]:
    """seeds  = config.harvest.seed_values
       harvested = {catalogue:[...], author_sort:[...], recipient_sort:[...],
                    origin_sort:[...], destination_sort:[...], language:[...]}"""
    person = (seeds.get("person") or ["Newton"])
    place = (seeds.get("place") or ["London"])
    yf = (seeds.get("year_from") or ["1600"])[0]
    yt = (seeds.get("year_to") or ["1700"])[0]
    kw = (seeds.get("keyword") or ["letter"])
    langs = harvested.get("language") or (seeds.get("language") or ["English"])
    cats = harvested.get("catalogue") or []

    def C(cat, path, note, matrix="core"):
        return {"kind": "search", "path": path, "type": cat, "matrix": matrix,
                "letter": "", "tags": ["search", cat, matrix], "note": note}

    cases: list[dict] = []

    # ── CORE ──────────────────────────────────────────────────────────────
    cases += [
        C("quick", f"forms/quick?{_qs({'everything': kw[0], 'search_type': 'quick'})}",
          f"quick search '{kw[0]}'"),
        C("author", f"forms/advanced?{_qs({'aut': person[0]})}", f"author ~ {person[0]}"),
        C("recipient", f"forms/advanced?{_qs({'rec': person[0]})}", f"recipient ~ {person[0]}"),
        C("mentioned", f"forms/advanced?{_qs({'ment': person[0]})}", f"mentions ~ {person[0]}"),
        C("origin", f"forms/advanced?{_qs({'pla_ori_name': place[0]})}", f"origin ~ {place[0]}"),
        C("destination", f"forms/advanced?{_qs({'pla_des_name': place[0]})}", f"destination ~ {place[0]}"),
        C("place-mentioned", f"forms/advanced?{_qs({'pla_ment_name': place[0]})}",
          f"place mentioned ~ {place[0]}"),
        C("content", f"forms/advanced?{_qs({'let_con': kw[0]})}", f"content keyword '{kw[0]}'"),
        C("language", f"forms/advanced?{_qs({'let_lang': langs[0]})}", f"language {langs[0]}"),
        C("date-range", f"forms/advanced?{_qs({'dat_from_year': yf, 'dat_to_year': yt})}",
          f"dates {yf}-{yt}"),
        C("object-type", f"forms/advanced?{_qs({'object_type': 'work'})}", "object_type=work"),
        C("combo-2", f"forms/advanced?{_qs({'aut': person[0], 'dat_from_year': yf})}",
          f"author {person[0]} + from {yf}"),
        C("combo-sort", f"forms/advanced?{_qs({'aut': person[0], 'sort': 'date-d'})}",
          f"author {person[0]} sorted date desc"),
    ]
    if cats:
        cases.append(C("catalogue", f"forms/advanced?{_qs({'col_cat': cats[0]})}",
                       f"catalogue '{cats[0]}'"))

    # ── FULL (everything above, plus…) ────────────────────────────────────
    full: list[dict] = []
    for s in SORT_OPTIONS:
        full.append(C("sort", f"forms/advanced?{_qs({'aut': person[0], 'sort': s})}",
                      f"author {person[0]} sort {s}", "full"))
    for p in place[:3]:
        full.append(C("origin", f"forms/advanced?{_qs({'pla_ori_name': p})}",
                      f"origin ~ {p}", "full"))
    for kwv in kw[1:]:
        full.append(C("content", f"forms/advanced?{_qs({'let_con': kwv})}",
                      f"content keyword '{kwv}'", "full"))
    for pn in person[1:]:
        full.append(C("author", f"forms/advanced?{_qs({'aut': pn})}", f"author ~ {pn}", "full"))
        full.append(C("any-person", f"forms/advanced?{_qs({'people': pn})}",
                      f"any-role person ~ {pn}", "full"))
    full += [
        C("combo-2", f"forms/advanced?{_qs({'aut': person[0], 'rec': person[-1]})}",
          f"author {person[0]} + recipient {person[-1]}", "full"),
        C("combo-2", f"forms/advanced?{_qs({'aut': person[0], 'pla_ori_name': place[0]})}",
          f"author {person[0]} + origin {place[0]}", "full"),
        C("combo-2", f"forms/advanced?{_qs({'pla_ori_name': place[0], 'pla_des_name': place[-1]})}",
          f"origin {place[0]} + destination {place[-1]}", "full"),
        C("combo-3",
          f"forms/advanced?{_qs({'aut': person[0], 'pla_ori_name': place[0], 'dat_from_year': yf})}",
          f"author + origin + from {yf}", "full"),
        C("unicode", f"forms/advanced?{_qs({'let_con': 'café'})}", "unicode keyword 'café'", "full"),
        C("quick-multi",
          f"forms/quick?{_qs({'everything': ' '.join(kw[:2]), 'search_type': 'quick'})}",
          "quick multi-word", "full"),
    ]
    for cat in cats[1:4]:
        full.append(C("catalogue", f"forms/advanced?{_qs({'col_cat': cat})}",
                      f"catalogue '{cat}'", "full"))
    for field in ("author_sort", "recipient_sort", "origin_sort", "destination_sort"):
        for v in (harvested.get(field) or [])[:2]:
            full.append(C(field.replace("_sort", "-exact"),
                          f"forms/advanced?{_qs({field: v})}", f"{field} = {v}", "full"))

    return cases + full


def complex_search_cases(seeds: dict) -> list[dict]:
    """The advanced-form filters the core/full matrix leaves out — per-role gender /
    role / organisation, repository + shelfmark, single & day-level dates, document
    type, the has-X switches, physical-feature fields, content-scope checkboxes —
    plus multi-filter combinations. Every param here is one search.js reads."""
    person = (seeds.get("person") or ["Newton"])
    place = (seeds.get("place") or ["London"])
    kw = (seeds.get("keyword") or ["letter"])
    role = (seeds.get("role") or ["philosopher"])
    repos = (seeds.get("repository") or ["Bodleian Library"])
    shelf = (seeds.get("shelfmark") or ["MS Ashmole"])
    dtypes = (seeds.get("document_type") or ["Letter"])
    yf = (seeds.get("year_from") or ["1600"])[0]
    yt = (seeds.get("year_to") or ["1700"])[0]

    def C(cat, params, note):
        return {"kind": "search", "path": f"forms/advanced?{_qs(params)}", "type": cat,
                "matrix": "full", "letter": "",
                "tags": ["search", cat, "full", "complex"], "note": note}

    cases = []
    for g in ("female", "male", "unknown"):
        cases.append(C("gender", {"aut_gend": g}, f"author gender {g}"))
    cases += [
        C("gender", {"rec_gend": "female"}, "recipient gender female"),
        C("gender", {"ment_gend": "female"}, "mentioned gender female"),
        C("gender", {"people_gend": "female"}, "any-role gender female"),
        C("role", {"aut_roles": role[0]}, f"author role {role[0]}"),
        C("role", {"rec_roles": role[-1]}, f"recipient role {role[-1]}"),
        C("role", {"ment_roles": role[0]}, f"mentioned role {role[0]}"),
        C("role", {"people_roles": role[-1]}, f"any-role role {role[-1]}"),
        C("organisation", {"aut_org": "true"}, "author is organisation"),
        C("organisation", {"rec_org": "true"}, "recipient is organisation"),
        C("organisation", {"ment_org": "true"}, "mentioned is organisation"),
        C("organisation", {"agent_org": "true"}, "any-role organisation"),
        C("any-place", {"locations": place[0]}, f"any-role place ~ {place[0]}"),
        C("date-single", {"dat_sin_year": yf}, f"single year {yf}"),
        C("date-single", {"dat_sin_year": yf, "dat_sin_month": "3", "dat_sin_day": "15"},
          f"single date {yf}-03-15"),
        C("date-day-range", {"dat_from_year": yf, "dat_from_month": "1", "dat_from_day": "1",
                             "dat_to_year": yt, "dat_to_month": "12", "dat_to_day": "31"},
          f"day-level range {yf}-01-01..{yt}-12-31"),
        C("shelfmark", {"let_shel": shelf[0]}, f"shelfmark ~ {shelf[0]}"),
        C("has-image", {"let_ima": "true"}, "has images"),
        C("has-transcription", {"let_trans": "true"}, "has transcription"),
        C("has-abstract", {"let_abst": "true"}, "has abstract"),
        C("printed-edition", {"let_pe": "true"}, "has printed edition"),
        C("seal", {"let_seal": "true"}, "has seal"),
        C("postmark", {"let_pmark": "true"}, "has postmark"),
        C("endorsement", {"let_end": "true"}, "has endorsement"),
        C("paper", {"let_pap_typ": "true"}, "has paper type"),
        C("content-scope", {"let_con": kw[0], "transcriptions": "true"},
          f"'{kw[0]}' in transcriptions only"),
        C("content-scope", {"let_con": kw[0], "abstracts": "true", "incipits": "true"},
          f"'{kw[0]}' in abstracts + incipits"),
    ]
    for r in repos:
        cases.append(C("repository", {"repository": r}, f"repository {r}"))
    for t in dtypes:
        cases.append(C("document-type", {"let_type": t}, f"document type {t}"))
    # combinations — the heaviest query shapes the form can produce
    cases += [
        C("combo-complex", {"aut": person[0], "aut_gend": "male", "rec_roles": role[0],
                            "dat_from_year": yf, "dat_to_year": yt},
          f"author {person[0]} male + recipient role + {yf}-{yt}"),
        C("combo-complex", {"repository": repos[0], "let_shel": shelf[0], "let_type": dtypes[0]},
          f"repository + shelfmark + type"),
        C("combo-complex", {"pla_ori_name": place[0], "pla_des_name": place[-1],
                            "let_lang": "Latin", "let_ima": "true", "sort": "date-d"},
          "origin + destination + Latin + has image, date desc"),
        C("combo-complex", {"people": person[-1], "people_gend": "male", "agent_org": "false",
                            "locations": place[0], "let_con": kw[0], "dat_sin_year": yf},
          "any-person + gender + any-place + keyword + single year"),
        C("combo-complex", {"ment_gend": "female", "let_trans": "true", "let_abst": "true",
                            "sort": "author-a"},
          "mentioned female + transcription + abstract, author asc"),
        C("combo-complex", {"aut": person[0], "repository": repos[0], "start": "50"},
          f"author + repository, page 2"),
    ]
    return cases


def pagination_cases(base_query: str, depths: list[int]) -> list[dict]:
    out = []
    for d in depths:
        if d == 0:
            continue
        sep = "&" if "?" in base_query else "?"
        out.append({
            "kind": "search", "path": f"{base_query}{sep}start={d}", "type": "pagination",
            "matrix": "full", "letter": "", "tags": ["search", "pagination", "full"],
            "note": f"pagination start={d}",
        })
    return out
