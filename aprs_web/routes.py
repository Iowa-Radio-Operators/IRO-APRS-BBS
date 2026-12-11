from math import ceil

from flask import Blueprint, current_app, jsonify, render_template, request, url_for

from . import db

bp = Blueprint("main", __name__)        # HTML pages
api = Blueprint("api", __name__)        # JSON, served by the shack-side service


def _page():
    return max(request.args.get("page", 1, type=int), 1)


def _per_page():
    return current_app.config["PER_PAGE"]


def _pager(total, page):
    pages = max(ceil(total / _per_page()), 1)

    def url(n):
        args = {**request.view_args, **request.args.to_dict(), "page": n}
        return url_for(request.endpoint, **args)

    return {"page": page, "pages": pages, "total": total, "url": url}


def _rows(rows):
    return [dict(r) for r in rows]


@bp.route("/")
def index():
    latest_b, _ = db.bulletins(per_page=5)
    latest_m, _ = db.messages(per_page=5)
    return render_template("index.html", stats=db.stats(),
                           bulletins=latest_b, messages=latest_m)


@bp.route("/bulletins")
def bulletins():
    f = {"q": request.args.get("q", "").strip(),
         "poster": request.args.get("poster", "").strip(),
         "urgent": request.args.get("urgent") == "1"}
    page = _page()
    rows, total = db.bulletins(**f, page=page, per_page=_per_page())
    return render_template("bulletins.html", rows=rows, f=f, pager=_pager(total, page))


@bp.route("/messages")
def messages():
    f = {k: request.args.get(k, "").strip() for k in ("q", "sender", "recipient")}
    page = _page()
    rows, total = db.messages(**f, page=page, per_page=_per_page())
    return render_template("messages.html", rows=rows, f=f, pager=_pager(total, page))


@bp.route("/heard")
def heard():
    f = {k: request.args.get(k, "").strip() for k in ("q", "source", "type", "channel")}
    page = _page()
    data = db.heard(q=f["q"], source=f["source"], ptype=f["type"], channel=f["channel"],
                    page=page, per_page=_per_page())
    return render_template("heard.html", data=data, st=db.heard_stats(f["channel"]), f=f,
                           pager=_pager(data["total"], page))


@bp.route("/mailbox/<callsign>")
def mailbox(callsign):
    call = db.normalize_call(callsign)
    box = request.args.get("box", "all")
    if box not in ("all", "in", "out"):
        box = "all"
    page = _page()
    rows, total = db.messages(involving=call, box=box, page=page, per_page=_per_page())
    return render_template("mailbox.html", rows=rows, call=call, box=box,
                           pager=_pager(total, page))


# ---- JSON API (read-only) --------------------------------------------------

def _api_per_page():
    n = request.args.get("per_page", type=int)
    return min(max(n, 1), 200) if n else _per_page()


@api.route("/api/bulletins")
def api_bulletins():
    page, per_page = _page(), _api_per_page()
    rows, total = db.bulletins(
        q=request.args.get("q", "").strip(),
        poster=request.args.get("poster", "").strip(),
        urgent=request.args.get("urgent") == "1",
        page=page, per_page=per_page)
    return jsonify(total=total, page=page, per_page=per_page, items=_rows(rows))


@api.route("/api/messages")
def api_messages():
    page, per_page = _page(), _api_per_page()
    box = request.args.get("box", "all")
    rows, total = db.messages(
        q=request.args.get("q", "").strip(),
        sender=request.args.get("sender", "").strip(),
        recipient=request.args.get("recipient", "").strip(),
        involving=request.args.get("involving", "").strip(),
        box=box if box in ("all", "in", "out") else "all",
        page=page, per_page=per_page)
    return jsonify(total=total, page=page, per_page=per_page, items=_rows(rows))


@api.route("/api/stats")
def api_stats():
    return jsonify(db.stats())


@api.route("/api/heard")
def api_heard():
    page, per_page = _page(), _api_per_page()
    data = db.heard(q=request.args.get("q", "").strip(),
                    source=request.args.get("source", "").strip(),
                    ptype=request.args.get("type", "").strip(),
                    channel=request.args.get("channel", "").strip(),
                    page=page, per_page=per_page)
    return jsonify(**data, page=page, per_page=per_page)


@api.route("/api/heard/stats")
def api_heard_stats():
    return jsonify(db.heard_stats(request.args.get("channel", "").strip()))
