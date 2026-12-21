#!/usr/bin/env python3
"""Command-line entry point (harvest / run / sweep).

The web UI (`python app.py`) is the primary interface; this is for scripting.
"""
from __future__ import annotations

import argparse
import sys
import threading

from pv import harvest as harvest_mod
from pv import report, runner, sweep as sweep_mod
from pv.config import ConfigError, load_config
from pv.db import DatabaseUnavailable
from pv.db import init as db_init
from pv.db import now_utc


def _boot(args):
    cfg = load_config(args.config)
    db_init(cfg.mongo_uri, cfg.mongo_db)
    return cfg


def cmd_harvest(args):
    cfg = _boot(args)
    harvest_mod.harvest(cfg)


def cmd_run(args):
    cfg = _boot(args)
    from pv.db import db

    cfg.profile(args.profile)
    rid = db().runs.insert_one({
        "status": "queued", "profile": args.profile, "note": "cli",
        "created_at": now_utc(),
        "servers": {"a": cfg.server_a, "b": cfg.server_b},
        "throttle": {"a": cfg.server_a["throttle"], "b": cfg.server_b["throttle"]},
        "config_snapshot": cfg.public_snapshot(),
        "samples_per_case": int(cfg.profile(args.profile).get(
            "samples_per_case", cfg.samples_per_case)), "workers": cfg.workers,
        "progress": {"done": 0, "total": 0}, "totals": {},
    }).inserted_id
    print(f"run {rid} — watch it at http://{cfg.web_host}:{cfg.web_port}/runs/{rid}")
    runner.execute_run(rid, cfg, args.profile, threading.Event())
    ov = report.run_overview(rid)
    print("verdicts:", (ov.get("run") or {}).get("totals"))


def cmd_retry(args):
    cfg = _boot(args)
    from bson.objectid import ObjectId
    print("totals:", runner.retry_errors(ObjectId(args.run), cfg))


def cmd_retest(args):
    """Re-run a finished run's flagged pages (slower on B / suspicious / blocking)
    as a separate run, with nothing else loading the servers. The parent run
    records the re-test's id; report.release_readiness reads its verdicts."""
    cfg = _boot(args)
    from bson.objectid import ObjectId
    from pv.db import db
    parent = ObjectId(args.run)
    rr = report.release_readiness(parent)
    flagged = {x["case_id"] for x in rr["slower"] + rr["review"] + rr["blockers"]}
    cases = list(db().corpus.find({"_id": {"$in": [ObjectId(i) for i in flagged]}}))
    run = db().runs.find_one({"_id": parent})
    prof = cfg.profile(run["profile"])
    rid = db().runs.insert_one({
        "status": "queued", "profile": run["profile"], "created_at": now_utc(),
        "note": f"isolated re-test of {len(cases)} flagged pages of run {parent}",
        "retest_of": parent,
        "servers": {"a": cfg.server_a, "b": cfg.server_b},
        "throttle": {"a": cfg.server_a["throttle"], "b": cfg.server_b["throttle"]},
        "config_snapshot": cfg.public_snapshot(),
        "samples_per_case": int(prof.get("samples_per_case", cfg.samples_per_case)),
        "workers": cfg.workers, "progress": {"done": 0, "total": 0}, "totals": {},
    }).inserted_id
    db().runs.update_one({"_id": parent}, {"$set": {"retest_run": rid}})
    print(f"re-test run {rid}: {len(cases)} flagged pages")
    runner.execute_run(rid, cfg, run["profile"], threading.Event(), cases=cases)


def cmd_retest_pixel(args):
    """Re-run a finished run's pages whose screenshots differ by more than
    --min-pct, as a separate run with nothing else loading the servers. The
    parent records it as pixel_retest_run; the report shows before → after."""
    cfg = _boot(args)
    from bson.objectid import ObjectId
    from pv.db import db
    parent = ObjectId(args.run)
    ids = [c["case_id"] for c in db().comparisons.find(
        {"run_id": parent, "pixel_diff.pct": {"$gt": args.min_pct}}, {"case_id": 1})]
    cases = list(db().corpus.find({"_id": {"$in": ids}}))
    run = db().runs.find_one({"_id": parent})
    rid = db().runs.insert_one({
        "status": "queued", "profile": run["profile"], "created_at": now_utc(),
        "note": f"isolated pixel re-check of {len(cases)} pages of run {parent}",
        "retest_of": parent,
        "servers": {"a": cfg.server_a, "b": cfg.server_b},
        "throttle": {"a": cfg.server_a["throttle"], "b": cfg.server_b["throttle"]},
        "config_snapshot": cfg.public_snapshot(),
        "samples_per_case": run.get("samples_per_case", 1),
        "workers": cfg.workers, "progress": {"done": 0, "total": 0}, "totals": {},
    }).inserted_id
    db().runs.update_one({"_id": parent}, {"$set": {"pixel_retest_run": rid}})
    print(f"pixel re-check run {rid}: {len(cases)} pages over {args.min_pct}%")
    runner.execute_run(rid, cfg, run["profile"], threading.Event(), cases=cases)


def cmd_import_sweep(args):
    """Load a standalone_sweep.py SQLite file into sweep_results / sweep_meta."""
    import json
    import sqlite3
    _boot(args)
    from pv.db import db
    con = sqlite3.connect(args.file)
    con.row_factory = sqlite3.Row
    # the imported file is the source of truth — drop earlier local sweep results
    db().sweep_results.delete_many({})
    db().sweep_meta.delete_many({})
    n = 0
    for r in con.execute("SELECT * FROM results"):
        d = dict(r)
        d["_id"] = d.pop("id")
        d["ok"] = bool(d["ok"])
        d["problems"] = json.loads(d["problems"] or "[]")
        db().sweep_results.replace_one({"_id": d["_id"]}, d, upsert=True)
        n += 1
    for t, k in con.execute("SELECT type, n_records FROM meta"):
        db().sweep_meta.update_one({"_id": t}, {"$set": {"n_records": k, "updated_at": now_utc()}},
                                   upsert=True)
    print(f"imported {n} records")


def cmd_export(args):
    """Write a run's self-contained HTML report to a file (for headless servers)."""
    _boot(args)
    import app as webapp
    q = "" if args.images else "?images=0"
    r = webapp.app.test_client().get(f"/runs/{args.run}/report.html{q}")
    with open(args.out, "wb") as fh:
        fh.write(r.data)
    print(f"{r.status_code}  {args.out}  {len(r.data) / 1e6:.1f} MB")


def cmd_sweep(args):
    cfg = _boot(args)
    types = [t.strip() for t in args.types.split(",") if t.strip()]
    print("sweep:", sweep_mod.sweep(cfg, types, workers=args.workers, limit=args.limit))


def main(argv=None):
    p = argparse.ArgumentParser(prog="pv")
    p.add_argument("-c", "--config", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("harvest", help="(re)build the corpus from server A's Solr")

    pr = sub.add_parser("run", help="execute a run synchronously")
    pr.add_argument("--profile", required=True)

    prr = sub.add_parser("retry", help="re-process a finished run's ERROR cases in place")
    prr.add_argument("--run", required=True)

    prt = sub.add_parser("retest", help="re-run a finished run's flagged pages in isolation")
    prt.add_argument("--run", required=True)

    prp = sub.add_parser("retest-pixel", help="re-run pages whose screenshots differ, in isolation")
    prp.add_argument("--run", required=True)
    prp.add_argument("--min-pct", type=float, default=1.0, help="re-check pages differing by more than this %%")

    pis = sub.add_parser("import-sweep", help="load a standalone_sweep.py SQLite file")
    pis.add_argument("file")

    pe = sub.add_parser("export", help="write a run's HTML report to a file")
    pe.add_argument("--run", required=True)
    pe.add_argument("--out", required=True)
    pe.add_argument("--images", action="store_true", help="include screenshots (much bigger)")

    ps = sub.add_parser("sweep", help="check EVERY profile record of the given types on server B")
    ps.add_argument("--types", required=True, help="comma-separated, e.g. repository,location,person")
    ps.add_argument("--workers", type=int, default=8)
    ps.add_argument("--limit", type=int, default=None, help="per type, for a trial")

    args = p.parse_args(argv)
    try:
        {"harvest": cmd_harvest, "run": cmd_run, "sweep": cmd_sweep, "retry": cmd_retry, "retest": cmd_retest, "retest-pixel": cmd_retest_pixel, "import-sweep": cmd_import_sweep, "export": cmd_export}[args.cmd](args)
    except (ConfigError, DatabaseUnavailable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
