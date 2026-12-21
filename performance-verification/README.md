# EMLO performance-verification

Standalone A/B verification harness for the EMLO front-end. It walks a corpus of
every static page, every browse page (all letter filters), a tagged sample of
every profile type, and an advanced/quick **search-query matrix**, loads each URL
on **server A** (reference) and **server B** (candidate) with a headless browser
under equal CDP bandwidth throttling, and reports:

* **Layout parity** — two signals, shown together on each case:
  * a **full-page screenshot pixel diff** (`pixelmatch`) — A | B | DIFF side by
    side, red where they differ;
  * a structural **DOM fingerprint** (all text / values / counts stripped,
    sibling-runs bucketed so 41 315 rows ≡ 41 000 rows) — the precise,
    data-independent verdict basis.
  A *same-record* page (profile / static) whose screenshots differ by more than
  `compare.pixel_diff_pct` is escalated to a layout finding even when the DOM
  fingerprint matched — that catches CSS / render regressions the DOM can't see.
* **Content differences** — auto-classified `DATA` (servers hold different
  records — expected, collapsed) vs `SUSPICIOUS` (a label / heading / button /
  column / behaviour changed — surfaced).
* **Timing / weight** — TTFB, FCP, DOMContentLoaded, load, settle; request count;
  bytes; DOM nodes. Median of N interleaved A/B samples. **Request count and
  bytes are the least data-confounded metrics** — lean on them.
* **Per-server invariants** — renders without JS errors, status parity, region
  not empty, profile has Short URL, etc. An issue on exactly one server →
  `ONE_SIDED` (red if the candidate **B** regressed, green if B is the clean side).

The **live web UI is the report**. Every list (runs / cases / corpus) is
server-side paginated with filters, so a 1 000-case run stays responsive. A run's
page also has an **Export report** button that downloads the whole run as one
self-contained HTML file (see *Export* below). Nothing is hardcoded — every knob
is in `config.yaml`. **MongoDB is required**; the app refuses to start if
`mongo_uri` is unreachable, and marks in-flight runs `failed` if it drops
mid-run.

## Run with Docker (recommended)

From the repo root. Needs Docker only; Mongo and Chromium are inside the images.

```bash
# step 1 is mandatory: without this file compose creates an empty folder in its place and the container will not start
cp performance-verification/config.docker.yaml performance-verification/config.docker.local.yaml
# edit the .local file: servers.a / servers.b url + auth, profiles. It is git-ignored: never commit credentials.
docker compose --profile perf up -d --build perf-verification     # UI at http://localhost:8900
docker compose --profile perf exec perf-verification python cli.py harvest
docker compose --profile perf exec perf-verification python cli.py run --profile smoke
```

`run` blocks the terminal until it finishes. To follow it, open the UI
(http://localhost:8900) and click the run, or start runs from the UI's **New run**
page instead. Wrong credentials show up as 401s and an empty corpus after `harvest`.
Other commands (`retry`, `retest`, `export`, `sweep`, ...) are listed by
`python cli.py --help`; the host-based release procedure is in `RUNBOOK.md`.

Then open the UI and click the run. The `perf` profile keeps it out of a plain
`docker compose up`. The UI has no login, so compose publishes it on `127.0.0.1` only (inside the container it listens on all interfaces).

To test a local branch, run it on the host (or another compose project) and point
`servers.b.url` at it, e.g. `http://host.docker.internal:5004/`. Both servers
should read the same Solr data, otherwise you compare data, not code.

### Maintenance

| What | How |
|---|---|
| Stop | `docker compose --profile perf stop perf-verification perf-mongo` |
| Results | Stored in the `perf_mongo` volume, so they survive restarts and rebuilds. |
| Exported reports | `reports/` is git-ignored and regenerated each run. Docker keeps it in the `perf_reports` volume. Download from the UI's **Export report** button. |
| Wipe all history | `docker compose --profile perf down -v` (deletes both volumes: results **and** exported reports) |
| Back up results | `docker compose --profile perf exec perf-mongo mongodump --archive > pv-backup.archive` (restore with `mongorestore --archive < pv-backup.archive`) |
| Upgrade Mongo | Change the `mongo:7` tag in `docker-compose.yml`; take a backup first. |
| Change config | Edit `config.docker.local.yaml`, then `docker compose --profile perf restart perf-verification` |
| After code changes | `docker compose --profile perf up -d --build perf-verification` |
| Upgrade Playwright | Change the pin in `requirements.txt`, rebuild (re-downloads Chromium, takes a few minutes). |
| Chromium crashes | Needs `shm_size: 1gb` (already set in `docker-compose.yml`). |
| Run says `failed: database unreachable` | `perf-mongo` is down; start it and re-run. |
| Disk | `page_captures` grows with every run (screenshots of non-PASS cases). Wipe with the line above when old runs are no longer needed. |

Config files: `config.yaml` (host install template), `config.docker.yaml`
(Docker template, Mongo at `perf-mongo`, UI on `0.0.0.0`), `*.local.yaml` (your
real copies, git-ignored). `RUNBOOK.md` covers the full release sign-off.

## Setup (without Docker)

```bash
cd performance-verification
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Edit `config.yaml`: `mongo_uri`, `servers.a` / `servers.b` (url + optional
`auth: {username, password}`), and `throttle` (equal bandwidth for both — a
`preset` (`none|dsl|cable|4g|3g|slow-3g`) or explicit `download_kbps` /
`upload_kbps` / `latency_ms`; per-server override allowed).

## Use

**Web UI (primary):**
```bash
python app.py            # http://127.0.0.1:8900
```
* **Harvest** — build the corpus from server A's Solr (`<host>/solr`), keeping
  only ids that also exist on server B.
* **New run** — pick a profile (`tiny` / `smoke` / `full`, defined in config) → queued.
* **Runs** — live status (`queued → running → completed | failed | cancelled`),
  progress bar, verdict counts. Paginated.
* **Run** → summary cards, timing/weight aggregates, per-kind breakdown, a
  **filterable + paginated** table of every case → click a row → **case detail**:
  A/B URLs (clickable) + DOM snapshots, the A | B | DIFF screenshots, structural
  diff, classified content diffs, full timing table, API-call comparison,
  per-server invariants.

**CLI:**
```bash
python cli.py harvest
python cli.py run --profile smoke
```

## Export

A run page has an **Export report** button that downloads
`GET /runs/<id>/report.html` — one self-contained HTML file (CSS inlined,
screenshots already inline as base64) with the run header, headline numbers, and
**every case in full** (screenshots, structural + text diffs, timing, API calls,
invariants). It opens in any browser with no server and no database.

* The button forwards the table's current filter, so on a big run you can narrow
  to e.g. `LAYOUT_DIFF` first and export just those (`?verdict=…&kind=…` on the
  route).
* A *without screenshots* link (`?images=0`) drops the base64 images for a small
  file.
* A full run with screenshots is a few MB per ~50 cases; everything renders at
  once, so for a 1 000-case `full` run, filter before exporting.

## Data model (MongoDB)

| collection | doc |
|---|---|
| `corpus` | one test case `{kind, path, type, tags[], exists_on}` |
| `runs` | `{status, profile, servers, throttle, progress, totals, summary, last_heartbeat}` |
| `page_captures` | per (run, case, server): timing, requests, bytes, console errors, fingerprint, gzipped HTML/text, screenshot (base64, non-PASS only) |
| `comparisons` | per (run, case): `verdict`, `pixel_diff.pct`, structural diff, classified content diffs, diff image (non-PASS only), timing/weight deltas |

## Notes

* Screenshots + pixel diff are computed for **every** case; the images (A / B /
  diff) are stored & shown only for **non-PASS** cases (`screenshots: always |
  never` just toggles capture entirely). Full-page, downscaled to
  `screenshot_max_width`, hard-capped at `screenshot_max_height_px`.
* Threading: one dispatcher drains `queued` runs (`max_concurrent_runs`); within
  a run a pool of `workers` threads each own their own Chromium and process
  cases in parallel. `workers: 1` = cleanest timing; CDP throttling insulates
  throttled runs from local contention either way.
* Server A and B need not share Solr data. When they don't, content text diffs
  are mostly `DATA`, the pixel diff on browse/search is mostly data (labelled as
  such), and the **structural fingerprint is the real pass/fail signal**; wall
  time is data-volume-influenced so lean on request count / bytes.
