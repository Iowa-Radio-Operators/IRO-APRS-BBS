"""Client for the shack-side data service (another instance of this app run
with TC2_MODE=api). One HTTP request per query, no caching, so the viewer shows
the database as it is at the moment of each page load."""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request

from flask import current_app


class RemoteError(Exception):
    pass


def get(path, params=None):
    cfg = current_app.config
    url = cfg["REMOTE_URL"].rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if cfg["REMOTE_PASSWORD"]:
        cred = f'{cfg["REMOTE_USER"]}:{cfg["REMOTE_PASSWORD"]}'.encode()
        req.add_header("Authorization", "Basic " + base64.b64encode(cred).decode())
    try:
        with urllib.request.urlopen(req, timeout=cfg["REMOTE_TIMEOUT"]) as resp:
            return json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as exc:  # incl. HTTPError, timeouts
        raise RemoteError(f"{url}: {exc}") from exc


def _clean(params):
    return {k: v for k, v in params.items() if v not in ("", None, False)}


def bulletins(q="", poster="", urgent=False, page=1, per_page=50):
    data = get("/api/bulletins", _clean({
        "q": q, "poster": poster, "urgent": 1 if urgent else "",
        "page": page, "per_page": per_page}))
    return data["items"], data["total"]


def messages(q="", sender="", recipient="", involving="", box="all", page=1, per_page=50):
    data = get("/api/messages", _clean({
        "q": q, "sender": sender, "recipient": recipient, "involving": involving,
        "box": box, "page": page, "per_page": per_page}))
    return data["items"], data["total"]


def stats():
    return get("/api/stats")


def heard(q="", source="", ptype="", channel="", page=1, per_page=50):
    return get("/api/heard", _clean({"q": q, "source": source, "type": ptype, "channel": channel,
                                     "page": page, "per_page": per_page}))


def heard_stats(channel=""):
    return get("/api/heard/stats", _clean({"channel": channel}))
