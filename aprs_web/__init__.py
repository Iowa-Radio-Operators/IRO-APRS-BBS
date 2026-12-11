import hmac
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlite3
from flask import Flask, Response, render_template, request

from . import db, remote
from .remote import RemoteError


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        DB_PATH=os.environ.get("TC2_DB_PATH", "aprs.db"),
        DISPLAY_TZ=os.environ.get("TC2_DISPLAY_TZ", "America/Chicago"),
        HEARD_DB_PATH=os.environ.get("TC2_HEARD_DB_PATH", "heard.db"),
        PER_PAGE=int(os.environ.get("TC2_PER_PAGE", "50")),
        SITE_NAME=os.environ.get("TC2_SITE_NAME", "TC2 APRS BBS Viewer"),
        AUTH_USER=os.environ.get("TC2_VIEWER_USER", "viewer"),
        AUTH_PASSWORD=os.environ.get("TC2_VIEWER_PASSWORD", ""),
        # "viewer" (default): HTML UI. "api": JSON only, for the shack machine.
        MODE=os.environ.get("TC2_MODE", "viewer"),
        # Set to the shack service URL to fetch live data on every page load.
        REMOTE_URL=os.environ.get("TC2_REMOTE_URL", ""),
        REMOTE_USER=os.environ.get("TC2_REMOTE_USER", "viewer"),
        REMOTE_PASSWORD=os.environ.get("TC2_REMOTE_PASSWORD", ""),
        REMOTE_TIMEOUT=float(os.environ.get("TC2_REMOTE_TIMEOUT", "5")),
    )
    if test_config:
        app.config.update(test_config)

    if app.config["MODE"] not in ("viewer", "api"):
        raise ValueError("TC2_MODE must be 'viewer' or 'api'")
    if app.config["REMOTE_URL"] and not app.config["REMOTE_URL"].startswith(("http://", "https://")):
        raise ValueError("TC2_REMOTE_URL must start with http:// or https://")
    if app.config["REMOTE_URL"] and app.config["MODE"] == "api":
        raise ValueError("TC2_MODE=api serves the local database; unset TC2_REMOTE_URL")

    try:
        tz = ZoneInfo(app.config["DISPLAY_TZ"])
    except ZoneInfoNotFoundError:
        tz = timezone.utc
        app.config["DISPLAY_TZ"] = "UTC"

    app.teardown_appcontext(db.close_conn)

    # ---- template helpers -------------------------------------------------
    @app.template_filter("localtime")
    def localtime(value, seconds=False):
        """BBS timestamps are UTC (SQLite CURRENT_TIMESTAMP); show local time."""
        try:
            dt = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")

    @app.context_processor
    def inject_globals():
        if app.config["REMOTE_URL"]:
            note = "live from the BBS data service"
        else:
            try:
                mtime = datetime.fromtimestamp(
                    Path(app.config["DB_PATH"]).stat().st_mtime, tz
                ).strftime("%Y-%m-%d %H:%M")
            except OSError:
                mtime = "unknown"
            note = f"database file last modified {mtime}"
        return {
            "site_name": app.config["SITE_NAME"],
            "display_tz": app.config["DISPLAY_TZ"],
            "data_note": note,
            "is_urgent": lambda b: b["type"] == "urgent" or b["text"].startswith("URGENT:"),
        }

    # ---- optional HTTP basic auth ----------------------------------------
    @app.before_request
    def require_auth():
        password = app.config["AUTH_PASSWORD"]
        if not password or request.endpoint == "healthz":
            return None
        auth = request.authorization
        if (
            auth
            and hmac.compare_digest(auth.username or "", app.config["AUTH_USER"])
            and hmac.compare_digest(auth.password or "", password)
        ):
            return None
        return Response(
            "Authentication required", 401,
            {"WWW-Authenticate": 'Basic realm="TC2 viewer"'},
        )

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'")
        return resp

    @app.errorhandler(RemoteError)
    def remote_unavailable(exc):
        app.logger.error("remote data service error: %s", exc)
        return render_template("error.html", detail=(
            "Could not reach the BBS data service on the shack machine. "
            "Check TC2_REMOTE_URL, the credentials, and the network link.")), 503

    @app.errorhandler(sqlite3.Error)
    def db_unavailable(exc):
        app.logger.error("database error on %s: %s", app.config["DB_PATH"], exc)
        return render_template("error.html", detail=(
            "The BBS database could not be read. Check that TC2_DB_PATH points "
            "at a current copy of aprs.db."
        )), 503

    @app.route("/healthz")
    def healthz():
        if app.config["REMOTE_URL"]:
            remote.get("/healthz")
        else:
            db.get_conn().execute("SELECT 1 FROM bulletins LIMIT 1")
        return {"status": "ok"}

    from .routes import api, bp
    if app.config["MODE"] == "viewer":
        app.register_blueprint(bp)
    if not app.config["REMOTE_URL"]:      # the remote-backed viewer has no data of its own to serve
        app.register_blueprint(api)
    return app
