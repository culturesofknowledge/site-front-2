# Solr 6.2 to 9.10.1 upgrade: what changed and how we handled it

Branch: `solr_upgrade`. All changes are under `docker-emlo/solr-conf/`. The upgrade itself is committed.
Last updated: 2026-12-23. Checked against the actual diffs (54 files, +248 / -698).

## Why each change was needed

### Docker image (`Dockerfile`)
| Change | Reason | How handled |
|---|---|---|
| `FROM solr:6.2` to `solr:9.10.1`, label 0.5.0 | The upgrade itself | Version bump |
| `sed` on `solr.in.sh` removed | Solr 9 no longer reads heap from that file | `ENV SOLR_HEAP=2048m` |
| `SOLR_HOME` set via `ENV` | Keep the old home path `/opt/solr/server/solr/home` | `ENV SOLR_HOME=...` |
| `-Dsolr.allowPaths=/data-solr` | Solr 9 refuses data dirs outside allowed paths; the cores keep data in `/data-solr` | `ENV SOLR_OPTS` |
| `mkdir /data-solr`, `chown solr:solr`, `USER solr` | Solr 9 runs as the `solr` user and must be able to write the data and home folders | `RUN` line plus final `USER solr` |

### `solr/home/solr.xml` (new file)
Solr 9 does not start cleanly without a `solr.xml` in the home folder (it falls back to a built-in one, finds no cores). We added the stock file from the 9.10.1 image.

### Schemas (all 18: 9 cores plus their `_stage` copies)
| Old | New | Reason |
|---|---|---|
| `TrieIntField`, `TrieLongField`, `TrieDoubleField`, `TrieDateField` (with `precisionStep`) | `IntPointField`, `LongPointField`, `DoublePointField`, `DatePointField`, `docValues="true"`, `precisionStep` removed | Trie fields were removed in Solr 9 |
| `LatLonType` and the `*_coordinate` dynamic field | `LatLonPointSpatialField` | `LatLonType` was removed; the coordinate sub-fields are not used by point fields |
| `<defaultSearchField>`, `<solrQueryParser>` | Removed | Both elements are gone since Solr 7 |

### `solrconfig.xml` (all 18)
| Old | New | Reason |
|---|---|---|
| `defaultSearchField` in the schema | `<str name="df">default_search_field</str>` on `/select` | Keeps the same default field for plain queries |
| `solr.LRUCache`, `solr.FastLRUCache` | `solr.CaffeineCache` | The old classes were removed. Without this the caches fail to load and the cores silently run uncached |
| python, ruby, php, phps, velocity, xslt response writers | Removed | Removed or unusable in Solr 9. The app only uses `wt=json` |
| `/browse` request handler (velocity) | Removed | Depends on the velocity writer |
| `<jmx/>`, `<lib/>` tags | Removed | No longer supported or point at paths that do not exist in 9 |
| `enableRemoteStreaming` | Removed | Disabled for security in Solr 9 |
| `luceneMatchVersion` 6.2.1 | 9.10 | Matches the new version |

### Things deliberately left alone
- Analyzers and field types in the text chain are unchanged. Solr logs "TokenFilterFactory is using deprecated 6.2.1 emulation" warnings. They are harmless.
- No application code changed for the upgrade. The Flask proxy (`views/solr.py`) only forwards queries, and the app only requests `wt=json`.

## Gotchas found along the way
1. **The live Solr 6 stack and the repo share the config.** `docker-compose-kush.yml` mounts `docker-emlo/solr-conf/solr/home` directly. With Solr 9 configs in the working tree, the Solr 6 container fails to load all 18 cores. Switch the stack and the configs together.
2. **Never point Solr 9 at `docker-emlo/solr-data`.** It holds Solr 6 indexes, which Solr 9 cannot open. Use a fresh data folder, or move the old one aside. Solr 9 needs a full reindex.
3. **`core.properties` files show as modified.** The indexer's core swap rewrites names and timestamps. Do not commit them.
4. **The indexer's `solrpy` dependency** is pinned to a git URL. PyPI `solrpy` 1.0.0 worked for testing.
5. **`index.py` starts child scripts with a bare `python`.** Put the venv's `bin` first on `PATH`.
6. **The indexer flushes Redis.** The Flask app does not use Redis, so this is harmless.
7. **`bug_fix/indexing_html` adds `dcterms_abstract_html`** to the `all`, `all_stage`, `works` and `works_stage` schemas. All four are needed or `all_stage` rejects the first batch with HTTP 400. When that branch merges, its one-line additions carry into the Solr 9 schemas.

## Verification status (2026-12-23, Solr 9.10.1 vs the Solr 6.2.1 baseline)
| Check | Result |
|---|---|
| All 18 cores load, no init failures | Pass |
| Full reindex into Solr 9 (36.3 min) | Pass. 10 "Problem with relationship" lines come from the indexer's `relationships.py`, not Solr |
| Record counts for all 9 cores, per-letter browse counts, letter-K ordering, accent probe vs `before_solr6.json` | Identical |
| Query timings (warm) | Same range as Solr 6 (a few ms) |
| App routes (browse, advanced, catalogues, collections), 8 profile types x 6 samples, uuid lookups, `uuid_related` queries | Pass (166 checks) |
| App `/solr` proxy vs direct Solr on 9 query shapes (sorts, facets, date ranges, browse prefix) | Identical responses |
| `/collection-year-data` on the largest repository (62,162 manifestations) | Pass, 61,914 works in 3 s |
| `/stats-new` (250 uuids, batched) | Pass |
| Headless Chromium on 25 pages (browse, advanced, 8 profile types) | Browse and advanced: no errors. Profiles: show data, but log a `/results` 400 and a JS error, see below |
| 7 sample searches (person, author, place, year, date range, text, mentioned) | Pass, no errors, sensible counts (e.g. Locke 3,771) |
| Comparison with prod (emlo.cottagelabs.com) | Not done |

### Issues seen that are NOT caused by the upgrade
- Profile pages opened directly log `/results?...numFound=0` returning 400 and a JS `Cannot read properties of null (reading 'style')`. The 400 comes from `views/solr.py` line 301, which rejects `numFound == 0` before any Solr call. This is the known dev-branch behaviour for profiles opened without a search behind them.
- `POST /stats` (marked "will be deleted") requests `peoples` instead of `people`. No frontend code uses it.
- `/about` and `/contribute` return 500 unless `PORTAL_URL` is set in the environment.

## Rollback
Switch the compose file and the configs back together: check out the previous `docker-emlo/solr-conf` from `dev`, and use the old `docker-emlo/solr-data`.

## Added after the upgrade was verified (all 18 schemas)
| Change | Reason |
|---|---|
| `ASCIIFoldingFilterFactory` in the text analyzers and `alphaOnlySort` | Accented and unaccented spellings match each other |
| `alphaOnlySort` keeps the first comma as a space | Browse lists surnames first: "Ka, C" before "Kaas, N" |
| `charFilter` removing `\p{M}` in the same analyzers | Some names store the accent as a separate character, which folding does not remove |

Both need a full reindex. Verified 2026-12-24 on a full reindex: record counts identical to the Solr 6 baseline,
letter K has no surname-order errors for people or places, accented and unaccented searches return equal counts,
and browse, search and the 8 profile types load in headless Chromium.
Deployment steps: `solr9-migration-steps.md`.
