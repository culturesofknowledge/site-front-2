#!/usr/bin/env python3
"""EMLO performance-verification — web UI + job queue.

Refuses to start unless the MongoDB in config.yaml is reachable. The UI is the
report; a run's page has an "Export report" button that downloads the whole run
as one self-contained HTML file (`/runs/<id>/report.html`).
"""
from __future__ import annotations

import math
import sys
import threading
from pathlib import Path

from bson.objectid import ObjectId
from flask import (Flask, Response, abort, flash, redirect, render_template,
                   request, url_for)

from pv import glossary
from pv import harvest as harvest_mod
from pv import report
from pv.config import ConfigError, load_config
from pv.db import DatabaseUnavailable, db, healthy
from pv.db import init as db_init
from pv.jobs import JobManager
from pv import live

try:
    CFG = load_config()
except ConfigError as exc:
    print(f"config error: {exc}", file=sys.stderr)
    sys.exit(2)

try:
    db_init(CFG.mongo_uri, CFG.mongo_db)
except DatabaseUnavailable as exc:
    print(f"\n  FATAL: {exc}\n\n  Set a reachable `mongo_uri` in config.yaml and retry.\n",
          file=sys.stderr)
    sys.exit(3)

JOBS = JobManager(CFG)
JOBS.start()
live.start()

app = Flask(__name__)
app.secret_key = "pv-local-ui"
_harvest_state: dict = {"running": False, "log": [], "result": None}
_APP_CSS = (Path(app.static_folder) / "app.css").read_text()


def _pager(page: int, per: int, total: int) -> dict:
    pages = max(1, math.ceil(total / per))
    page = min(max(1, page), pages)
    return {"page": page, "per": per, "total": total, "pages": pages,
            "has_prev": page > 1, "has_next": page < pages,
            "start": (page - 1) * per + 1 if total else 0,
            "end": min(page * per, total)}


def _int(name, default):
    try:
        return int(request.args.get(name, default))
    except (TypeError, ValueError):
        return default


@app.context_processor
def _inject():
    return {"db_ok": healthy(), "cfg": CFG, "active_runs": JOBS.active_run_ids(),
            "VERDICT_CLASS": report.VERDICT_CLASS, "gloss": glossary,
            "args": request.args}


@app.route("/guide")
def guide():
    return render_template("guide.html")


@app.route("/live")
def live_page():
    return render_template("live.html")


@app.route("/api/live")
def api_live():
    return live.status()


@app.route("/")
def index():
    return redirect(url_for("runs"))


# ── runs ───────────────────────────────────────────────────────────────────
@app.route("/runs")
def runs():
    page, per = _int("page", 1), CFG.page_size
    rows, total = report.list_runs(page, per)
    return render_template("runs.html", runs=rows, pager=_pager(page, per, total))


@app.route("/runs/new", methods=["GET", "POST"])
def new_run():
    if request.method == "POST":
        try:
            rid = JOBS.enqueue(request.form.get("profile", "").strip(),
                               request.form.get("note", "").strip())
        except ConfigError as exc:
            flash(str(exc), "error")
            return redirect(url_for("new_run"))
        flash(f"run {rid} queued", "ok")
        return redirect(url_for("run_detail", run_id=rid))
    return render_template("new_run.html", profiles=list(CFG.profiles))


@app.route("/runs/<run_id>")
def run_detail(run_id):
    ov = report.run_overview(run_id)
    if not ov:
        abort(404)
    f = {k: (request.args.get(k) or None) for k in ("verdict", "kind", "type", "q", "only")}
    page, per = _int("page", 1), CFG.page_size
    rows, total = report.run_case_rows(run_id, f, page, per)
    release = report.release_readiness(run_id) if ov["run"].get("status") == "completed" else None
    return render_template("run_detail.html", ov=ov, run=ov["run"], rows=rows, release=release,
                           filters=f, pager=_pager(page, per, total))


@app.route("/runs/<run_id>/report.html")
def run_report_html(run_id):
    f = {k: (request.args.get(k) or None) for k in ("verdict", "kind", "type", "q", "only")}
    images = request.args.get("images", "1") != "0"
    rep = report.run_report(run_id, f, images=images)
    if not rep:
        abort(404)
    html = render_template("report.html", app_css=_APP_CSS, images=images, filters=f, **rep)
    resp = Response(html, mimetype="text/html")
    resp.headers["Content-Disposition"] = f'attachment; filename="pv-run-{run_id[-8:]}.html"'
    return resp


@app.route("/api/runs/<run_id>")
def api_run(run_id):
    r = report.get_run(run_id)
    if not r:
        abort(404)
    return {"status": r.get("status"), "progress": r.get("progress", {}),
            "totals": r.get("totals", {}), "duration_s": r.get("duration_s")}


@app.route("/runs/<run_id>/cases/<case_id>")
def case_detail(run_id, case_id):
    d = report.case_detail(run_id, case_id)
    if not d:
        abort(404)
    return render_template("case_detail.html", d=d, run_id=run_id)


@app.route("/runs/<run_id>/rendered/<case_id>")
def case_rendered(run_id, case_id):
    server = request.args.get("server", "a")
    return Response(report.case_rendered_html(run_id, case_id, server) or "<em>no snapshot</em>",
                    mimetype="text/html")


@app.route("/runs/<run_id>/cancel", methods=["POST"])
def cancel_run(run_id):
    JOBS.cancel(run_id)
    flash("cancellation requested", "ok")
    return redirect(url_for("run_detail", run_id=run_id))


@app.route("/runs/<run_id>/delete", methods=["POST"])
def delete_run(run_id):
    rid = ObjectId(run_id)
    db().comparisons.delete_many({"run_id": rid})
    db().page_captures.delete_many({"run_id": rid})
    db().runs.delete_one({"_id": rid})
    flash("run deleted", "ok")
    return redirect(url_for("runs"))


# ── corpus ─────────────────────────────────────────────────────────────────
@app.route("/corpus")
def corpus():
    groups = list(db().corpus.aggregate([
        {"$group": {"_id": {"kind": "$kind", "type": "$type"}, "n": {"$sum": 1}}},
        {"$sort": {"n": -1}}]))
    tag_counts = list(db().corpus.aggregate([
        {"$unwind": "$tags"}, {"$group": {"_id": "$tags", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}}]))
    f = {k: (request.args.get(k) or None) for k in ("kind", "type", "tag", "q")}
    page, per = _int("page", 1), CFG.page_size
    rows, total = report.corpus_page(f, page, per)
    return render_template("corpus.html", groups=groups, tag_counts=tag_counts,
                           sample=rows, total=db().corpus.count_documents({}),
                           filters=f, pager=_pager(page, per, total))


@app.route("/harvest", methods=["GET", "POST"])
def harvest():
    if request.method == "POST" and not _harvest_state["running"]:
        _harvest_state.update(running=True, log=[], result=None)

        def _run():
            try:
                _harvest_state["result"] = harvest_mod.harvest(
                    CFG, log=lambda m: _harvest_state["log"].append(str(m)))
            except Exception as exc:
                _harvest_state["log"].append(f"ERROR: {exc}")
            finally:
                _harvest_state["running"] = False

        threading.Thread(target=_run, daemon=True).start()
        return redirect(url_for("harvest"))
    return render_template("harvest.html", state=_harvest_state,
                           corpus_n=db().corpus.count_documents({}))


@app.route("/api/harvest")
def api_harvest():
    return {"running": _harvest_state["running"], "log": _harvest_state["log"][-200:],
            "result": _harvest_state["result"]}


if __name__ == "__main__":
    print(f"  performance-verification UI  ->  http://{CFG.web_host}:{CFG.web_port}")
    app.run(host=CFG.web_host, port=CFG.web_port, threaded=True, use_reloader=False)
