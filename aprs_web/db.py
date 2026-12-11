"""Read-only access to the TC2 APRS BBS SQLite database.

The viewer never writes. Connections are opened with SQLite's ``mode=ro`` URI
flag and ``PRAGMA query_only`` as a second guard.
"""
import re
import sqlite3
from pathlib import Path

from flask import current_app, g


def get_conn():
    if "db" not in g:
        uri = Path(current_app.config["DB_PATH"]).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        g.db = conn
    return g.db


def heard_sources(spec):
    """Parse TC2_HEARD_DB_PATH: 'path' or 'LABEL=path,LABEL2=path2' -> [(label, path)]."""
    out = []
    for part in (x.strip() for x in spec.split(",") if x.strip()):
        label, sep, path = part.partition("=")
        if not sep or "/" in label or "\\" in label:      # plain path (an '=' after a slash is part of it)
            label, path = "", part
        label = re.sub(r"[^A-Za-z0-9._ -]", "_", label.strip())
        out.append((label, path.strip()))
    return out


def _open_heard():
    """One read-only connection over every existing heard database, plus a UNION
    subquery named heard with a 'channel' column. Returns None if there is no data file."""
    found = [(label, Path(path)) for label, path in heard_sources(current_app.config["HEARD_DB_PATH"])
             if Path(path).exists()]
    if not found:
        return None
    conn = sqlite3.connect(found[0][1].resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    selects, labels = [], []
    for i, (label, path) in enumerate(found):
        schema = "main" if i == 0 else f"s{i}"
        if i:
            conn.execute("ATTACH DATABASE ? AS " + schema, (path.resolve().as_uri() + "?mode=ro",))
        has_table = conn.execute(
            f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='heard'").fetchone()
        if has_table:
            selects.append(f"SELECT id, timestamp, source, destination, path, type, addressee, text, "
                           f"'{label}' AS channel FROM {schema}.heard")
            labels.append(label)
    conn.execute("PRAGMA query_only = ON")
    if not selects:
        conn.close()
        return None
    g.heard_table = "(" + " UNION ALL ".join(selects) + ") AS heard"
    g.heard_labels = labels
    return conn


def get_heard_conn():
    """Connection to the heard database(s), or None if there is no data yet."""
    if "heard_db" not in g:
        g.heard_db = _open_heard()
    return g.heard_db


def close_conn(_exc=None):
    for key in ("db", "heard_db"):
        conn = g.pop(key, None)
        if conn is not None:
            conn.close()


# ---------------------------------------------------------------- helpers

def normalize_call(value):
    """Same rule the BBS uses: drop the SSID, uppercase."""
    return (value or "").strip().split("-")[0].upper()


def like_term(term):
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _call_clause(column, call):
    """Match a callsign with or without an SSID (K0ABC matches K0ABC-9)."""
    return (
        f"(UPPER({column}) = ? OR UPPER({column}) LIKE ? ESCAPE '\\')",
        [call, f"{call}-%"],
    )


def _fetch_page(conn, select, table, where, params, page, per_page):
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM {table} {clause}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT {select} FROM {table} {clause} "
        "ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?",
        [*params, per_page, (page - 1) * per_page],
    ).fetchall()
    return rows, total


# Note: the BBS's PU command stores urgent bulletins with type='normal' and an
# "URGENT:" text prefix (commands.py never passes urgent=True), so both forms
# are treated as urgent here.
URGENT_SQL = "(type = 'urgent' OR text LIKE 'URGENT:%')"


# ---------------------------------------------------------------- queries

def _local_bulletins(q="", poster="", urgent=False, page=1, per_page=50):
    where, params = [], []
    if q:
        where.append("text LIKE ? ESCAPE '\\'")
        params.append(like_term(q))
    if poster:
        sql, p = _call_clause("poster", normalize_call(poster))
        where.append(sql)
        params += p
    if urgent:
        where.append(URGENT_SQL)
    return _fetch_page(
        get_conn(), "id, text, poster, timestamp, type", "bulletins",
        where, params, page, per_page,
    )


def _local_messages(q="", sender="", recipient="", involving="", box="all", page=1, per_page=50):
    """``involving`` + ``box`` give a mailbox view (in / out / all)."""
    where, params = [], []
    if q:
        where.append("text LIKE ? ESCAPE '\\'")
        params.append(like_term(q))
    if sender:
        sql, p = _call_clause("sender", normalize_call(sender))
        where.append(sql)
        params += p
    if recipient:
        sql, p = _call_clause("recipient", normalize_call(recipient))
        where.append(sql)
        params += p
    if involving:
        call = normalize_call(involving)
        s_sql, s_p = _call_clause("sender", call)
        r_sql, r_p = _call_clause("recipient", call)
        if box == "in":
            where.append(r_sql)
            params += r_p
        elif box == "out":
            where.append(s_sql)
            params += s_p
        else:
            where.append(f"({s_sql} OR {r_sql})")
            params += s_p + r_p
    return _fetch_page(
        get_conn(), "id, sender, recipient, text, timestamp", "messages",
        where, params, page, per_page,
    )


def _local_stats():
    conn = get_conn()
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "bulletins": one("SELECT COUNT(*) FROM bulletins"),
        "urgent": one(f"SELECT COUNT(*) FROM bulletins WHERE {URGENT_SQL}"),
        "messages": one("SELECT COUNT(*) FROM messages"),
        "top_posters": [dict(r) for r in conn.execute(
            "SELECT UPPER(poster) AS call, COUNT(*) AS n FROM bulletins "
            "GROUP BY call ORDER BY n DESC, call LIMIT 5")],
        "top_recipients": [dict(r) for r in conn.execute(
            "SELECT UPPER(recipient) AS call, COUNT(*) AS n FROM messages "
            "GROUP BY call ORDER BY n DESC, call LIMIT 5")],
    }


HEARD_COLUMNS = "id, timestamp, source, destination, path, type, addressee, text, channel"


def _no_table(exc):
    return "no such table" in str(exc)


def _local_heard(q="", source="", ptype="", channel="", page=1, per_page=50):
    conn = get_heard_conn()
    if conn is None:
        return {"available": False, "items": [], "total": 0}
    where, params = [], []
    if q:
        where.append("(text LIKE ? ESCAPE '\\' OR addressee LIKE ? ESCAPE '\\' OR source LIKE ? ESCAPE '\\')")
        params += [like_term(q)] * 3
    if source:
        sql, p = _call_clause("source", normalize_call(source))
        where.append(sql)
        params += p
    if ptype:
        where.append("type = ?")
        params.append(ptype)
    if channel:
        where.append("channel = ?")
        params.append(channel)
    try:
        rows, total = _fetch_page(conn, HEARD_COLUMNS, g.heard_table, where, params, page, per_page)
    except sqlite3.OperationalError as exc:
        if _no_table(exc):
            return {"available": False, "items": [], "total": 0}
        raise
    return {"available": True, "items": [dict(r) for r in rows], "total": total}


def _local_heard_stats(channel=""):
    conn = get_heard_conn()
    if conn is None:
        return {"available": False}
    all_t = g.heard_table
    # with a channel selected, the cards / top stations / types describe just that channel;
    # the dropdown list of channels always covers everything
    t = f"(SELECT * FROM {all_t} WHERE channel = ?)" if channel else all_t
    args = (channel,) if channel else ()
    one = lambda sql: conn.execute(sql, args).fetchone()[0]  # noqa: E731
    many = lambda sql: [dict(r) for r in conn.execute(sql, args)]  # noqa: E731
    try:
        return {
            "available": True,
            "total": one(f"SELECT COUNT(*) FROM {t}"),
            "last_hour": one(f"SELECT COUNT(*) FROM {t} WHERE timestamp >= datetime('now','-1 hour')"),
            "last_24h": one(f"SELECT COUNT(*) FROM {t} WHERE timestamp >= datetime('now','-1 day')"),
            "stations_24h": one(f"SELECT COUNT(DISTINCT UPPER(source)) FROM {t} "
                                "WHERE source IS NOT NULL AND timestamp >= datetime('now','-1 day')"),
            "newest": one(f"SELECT MAX(timestamp) FROM {t}"),
            "types": many(f"SELECT type, COUNT(*) AS n FROM {t} GROUP BY type ORDER BY n DESC"),
            "top_sources_24h": many(
                f"SELECT UPPER(source) AS call, COUNT(*) AS n FROM {t} "
                "WHERE source IS NOT NULL AND timestamp >= datetime('now','-1 day') "
                "GROUP BY call ORDER BY n DESC, call LIMIT 5"),
            "channels": [dict(r) for r in conn.execute(
                f"SELECT channel, COUNT(*) AS n FROM {all_t} GROUP BY channel ORDER BY channel")]
            if len(g.heard_labels) > 1 else [],
        }
    except sqlite3.OperationalError as exc:
        if _no_table(exc):
            return {"available": False}
        raise


# ------------------------------------------------------------- dispatchers
# With TC2_REMOTE_URL set, every call goes to the shack-side data service, so
# each page load reflects the BBS database as it is at that moment.

def _remote():
    if current_app.config.get("REMOTE_URL"):
        from . import remote
        return remote
    return None


def bulletins(**kw):
    r = _remote()
    return r.bulletins(**kw) if r else _local_bulletins(**kw)


def messages(**kw):
    r = _remote()
    return r.messages(**kw) if r else _local_messages(**kw)


def stats():
    r = _remote()
    return r.stats() if r else _local_stats()


def heard(**kw):
    r = _remote()
    return r.heard(**kw) if r else _local_heard(**kw)


def heard_stats(channel=""):
    r = _remote()
    return r.heard_stats(channel) if r else _local_heard_stats(channel)
