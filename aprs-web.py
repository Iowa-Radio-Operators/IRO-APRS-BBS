#!/usr/bin/env python3
"""IRO APRS web portal: the forward-facing side of the BBS.

Run this on the web server (or anywhere that is NOT the BBS box). It never talks
to the radio and never writes to the BBS databases.

  Viewer (default)  Serves the HTML pages. Point it at the BBS box with
                    --remote-url so every page load fetches live data:

                      python aprs-web.py --remote-url http://127.0.0.1:9000 \
                          --remote-password LINKSECRET

  Data service      Run on the BBS box (read-only against aprs.db / heard.db) and
                    reach it from the web server over an SSH tunnel / VPN:

                      python aprs-web.py --mode api --bind 127.0.0.1:9000 \
                          --password LINKSECRET --db aprs.db --heard-db heard.db

Every option can also be set with the TC2_* environment variables listed in
example_web.env; command-line options win. It starts gunicorn when available
(pip install -r requirements-web.txt), or Flask's dev server with --dev.
"""
import argparse
import os
import sys

# option -> environment variable read by aprs_web.create_app()
ENV_MAP = {
    "mode": "TC2_MODE",
    "db": "TC2_DB_PATH",
    "heard_db": "TC2_HEARD_DB_PATH",
    "remote_url": "TC2_REMOTE_URL",
    "remote_user": "TC2_REMOTE_USER",
    "remote_password": "TC2_REMOTE_PASSWORD",
    "user": "TC2_VIEWER_USER",
    "password": "TC2_VIEWER_PASSWORD",
    "tz": "TC2_DISPLAY_TZ",
    "site_name": "TC2_SITE_NAME",
    "per_page": "TC2_PER_PAGE",
}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="IRO APRS web portal (viewer or BBS data service).")
    p.add_argument("--mode", choices=("viewer", "api"), help="viewer = HTML pages (default); api = JSON data service for the BBS box")
    p.add_argument("--bind", help="host:port to listen on (default 127.0.0.1:8000)")
    p.add_argument("--workers", type=int, help="gunicorn workers (default 2)")
    p.add_argument("--dev", action="store_true", help="use Flask's dev server instead of gunicorn")
    p.add_argument("--db", help="path to aprs.db (api mode / local viewer)")
    p.add_argument("--heard-db", help="path to heard.db, or 'label=path,label=path' for several radios")
    p.add_argument("--remote-url", help="viewer: BBS data service URL; fetched live on every page load")
    p.add_argument("--remote-user", help="viewer: user for the data service (default viewer)")
    p.add_argument("--remote-password", help="viewer: password for the data service")
    p.add_argument("--user", help="basic-auth user for this app (default viewer)")
    p.add_argument("--password", help="basic-auth password for this app; empty = no login")
    p.add_argument("--tz", help="display timezone (default America/Chicago)")
    p.add_argument("--site-name", help="title shown in the page header")
    p.add_argument("--per-page", help="rows per page (default 50)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    for opt, env in ENV_MAP.items():
        value = getattr(args, opt)
        if value is not None:
            os.environ[env] = str(value)
    if args.bind:
        os.environ["TC2_BIND"] = args.bind
    if args.workers:
        os.environ["TC2_WORKERS"] = str(args.workers)

    # Import here so the TC2_* variables above are in place first.
    from aprs_web import create_app
    app = create_app()
    bind = os.environ.get("TC2_BIND", "127.0.0.1:8000")
    host, _, port = bind.rpartition(":")
    host = host or "127.0.0.1"

    mode = app.config["MODE"]
    where = f"live from {app.config['REMOTE_URL']}" if app.config["REMOTE_URL"] else app.config["DB_PATH"]
    print(f"IRO APRS web: mode={mode}, data={where}, listening on {bind}")
    if not app.config["AUTH_PASSWORD"] and host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: listening on a non-loopback address with no password set.", file=sys.stderr)

    if args.dev:
        app.run(host=host, port=int(port), debug=False)
        return 0

    try:
        from gunicorn.app.base import BaseApplication
    except ImportError:
        print("gunicorn is not installed: pip install -r requirements-web.txt (or use --dev)", file=sys.stderr)
        return 1

    class Server(BaseApplication):
        def load_config(self):
            self.cfg.set("bind", bind)
            self.cfg.set("workers", int(os.environ.get("TC2_WORKERS", "2")))
            self.cfg.set("threads", 2)
            self.cfg.set("timeout", 30)
            self.cfg.set("accesslog", "-")
            self.cfg.set("errorlog", "-")

        def load(self):
            return app

    Server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
