          # EMLO release test — runbook

          Two tests, one combined report at the end.

          | Test | Where | What | Time |
          |---|---|---|---|
          | **All records** | DigitalOcean (`ssh emlo-2`) | every profile record (~9.68 lakh) on emlo **and** emlo2: page loads, record data identical, load time | ~3 days |
          | **Pixel match** | Laptop | ~9,400 profile pages screenshotted on both; shows only pages **under 90% match** | ~5 hours |

          - A = `https://emlo.cottagelabs.com` (current code), B = `https://emlo2.cottagelabs.com` (`performance_testing` branch).
          - Credentials live only in `config.local.yaml` / `config-pixel.local.yaml` (git-ignored) and in the commands below. The repo is public: never commit them.

          ---

          ## 0. Before starting — data must match

          Run **after the emlo2 reindex finishes**. Every core must show the same count on both servers:

          ```bash
          for c in works people locations institutions manifestations images comments resources; do
            for h in emlo emlo2; do
              printf "%-15s %-6s " $c $h
              curl -s -u USER:PASSWORD \
                "https://$h.cottagelabs.com/solr/$c/select?q=*:*&rows=0&wt=json" | grep -o '"numFound":[0-9]*'
            done
          done
          ```

          If the counts differ, stop: the comparison would report data differences, not code problems.

          ---

          ## 1. All records — DigitalOcean

          Code is already at `~/performance-verification` on the server (copied with rsync; it is **not** in git).
          Only `standalone_sweep.py` is used there. No Mongo, no browser, Python 3 only.

          **Start:**
          ```bash
          ssh emlo-2
          cd ~/performance-verification
          nohup python3 standalone_sweep.py \
            --base https://emlo2.cottagelabs.com --compare https://emlo.cottagelabs.com \
            --auth USER:PASSWORD \
            --workers 8 --out sweep.sqlite > sweep.log 2>&1 &
          ```
          It keeps running after you log out.

          **Progress:**
          ```bash
          tail -5 ~/performance-verification/sweep.log
          ```
          Lines look like `[person] 12000/41315 problems=0 4.1/s`. Types run in this order:
          repository → location → person → work → image → manifestation → comment → resource.

          **How to know it is finished.** All three are true:
          1. The last line of `sweep.log` is **`done`**.
          2. `pgrep -f standalone_sweep.py` prints nothing (the process has exited).
          3. `sweep.log` has a `[resource] … N/N` line (the last type reached its total).

          **If it stopped early** (server reboot, crash, `done` missing but no process): run the **same start command again**. It skips records already checked OK and carries on.

          ---

          ## 2. Pixel match — laptop

          ```bash
          mongod --dbpath /home/jarvis/data &          # skip if Mongo is already running
          cd ~/work/cottagelabs/site-front-2/performance-verification

          # optional dry run first: 12 links, ~1 min
          .venv/bin/python cli.py -c config-pixel.local.yaml run --profile pixel-trial

          # real run
          .venv/bin/python cli.py -c config-pixel.local.yaml harvest
          nohup .venv/bin/python cli.py -c config-pixel.local.yaml run --profile pixel > pixel.log 2>&1 &
          ```

          - **Run id:** first line of `pixel.log` (`run <id> — watch it at …`). Note it down.
          - **Progress:** `tail -3 pixel.log`, or `.venv/bin/python app.py` and open http://127.0.0.1:8900
          - **Finished:** `pixel.log` has a line `run <id>: completed {…}` followed by `verdicts: {…}`.
          - Mongo stops when its terminal closes. Keep that terminal open (or start it with `nohup`).

          ---

          ## 3. Build the final report — laptop

          ```bash
          cd ~/work/cottagelabs/site-front-2/performance-verification

          # bring the all-records results back from DigitalOcean
          scp emlo-2:~/performance-verification/sweep.sqlite .
          .venv/bin/python cli.py -c config-pixel.local.yaml import-sweep sweep.sqlite

          # one combined report: pixel match + all records + speed + verdict
          .venv/bin/python cli.py -c config-pixel.local.yaml export \
            --run <pixel-run-id> --out reports/final-report.html --images
          ```

          Open `reports/final-report.html` in a browser (self-contained, works offline).
          A partial report works too: copy `sweep.sqlite` back while the sweep is still running and repeat these steps.

          **What the report shows (top section):**
          - **OK to roll out?** GO / GO AFTER REVIEW / NO-GO, with the reason.
          - **Confidence**, with the checklist behind it.
          - **Screenshot match:** "every page ≥ 90% identical", or the list of pages under 90%, linking to A | B | diff screenshots.
          - **Every page checked:** per type, records / OK / failed / identical on A and B / load time A → B.
          - **Is it faster?** median change, B against A.

          A sample is at `reports/SAMPLE-final-report.html` (12 pages + 610 repositories, taken during the reindex).

          ---

          ## Reading the results

          - **ONE_SIDED, worse side A:** the old code's JS error on profile pages (`Cannot read properties of null (reading 'style')`). The branch fixes it, so this is expected and good.
          - **"Layout differences explained by data":** list pages where only *which records* appear differs. Re-checked automatically: same page skeleton and table row layout.
          - **Home page catalogue box failing on both servers** comes from the external Bodleian portal behind `/catalogues`. Not caused by the branch.
          - Earlier result (27 Oct, before the reindex): `reports/release-2026-10-27.html`. 522 pages, 0 blockers, B 26% faster.
