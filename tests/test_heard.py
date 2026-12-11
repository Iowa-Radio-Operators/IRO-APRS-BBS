import sqlite3
import sys
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import heard as bbs_heard  # noqa: E402  (the BBS's own heard.db schema)


class hl:  # noqa: N801
    # A second radio's heard.db (e.g. 144.390) also carries a channel label column.
    SCHEMA = bbs_heard.SCHEMA.replace("raw BLOB", "raw BLOB, channel TEXT")

from aprs_web import create_app

ROWS = [
    # timestamp (UTC), source, dest, path, type, addressee, text
    ("2026-12-08 15:00:00", "N0CALL-7", "APRS", "WIDE1-1*,WIDE2-1", "Message", "K0ABC-9", "Meet at 15:00"),
    ("2026-12-08 15:01:00", "W0XYZ", "APRS", "WIDE1-1", "PositionReport", None, "!4903.50N/07201.75W-Hello"),
    ("2026-12-08 15:02:00", "K0ABC-9", "APRS", "", "StatusReport", None, ">100% ready <i>x</i>"),
    ("2026-12-08 15:03:00", None, None, "", "UNDECODED", None, "·garbage"),
]


@pytest.fixture
def heard_db(tmp_path):
    path = tmp_path / "heard.db"
    c = sqlite3.connect(path)
    c.executescript(hl.SCHEMA)
    c.executemany("INSERT INTO heard (timestamp, source, destination, path, type, addressee, text) "
                  "VALUES (?,?,?,?,?,?,?)", ROWS)
    c.commit(); c.close()
    return path


@pytest.fixture
def hclient(db_path, heard_db):
    app = create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": str(heard_db), "PER_PAGE": 50})
    return app.test_client()


def test_heard_page_and_filters(hclient):
    html = hclient.get("/heard").get_data(as_text=True)
    assert "Meet at 15:00" in html and "&rarr; <b>K0ABC-9</b>" in html
    assert "2026-12-08 09:00:00" in html                       # UTC -> America/Chicago
    j = lambda qs: hclient.get("/api/heard" + qs).get_json()   # noqa: E731
    assert j("")["total"] == 4
    assert j("?source=k0abc")["total"] == 1                    # SSID-insensitive
    assert j("?type=Message")["total"] == 1
    assert j("?q=K0ABC")["total"] == 2                         # matches sender, addressee or text
    assert j("?q=%25")["total"] == 1                           # literal %
    assert [r["id"] for r in j("")["items"]] == [4, 3, 2, 1]   # newest first
    assert "raw" not in j("")["items"][0]


def test_heard_html_is_escaped(hclient):
    html = hclient.get("/heard?q=ready").get_data(as_text=True)
    assert "&lt;i&gt;x&lt;/i&gt;" in html and "<i>x</i>" not in html


def test_no_heard_db_yet_is_a_friendly_page_not_an_error(db_path, tmp_path):
    c = create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": str(tmp_path / "missing.db")}).test_client()
    r = c.get("/heard")
    assert r.status_code == 200 and b"No heard-packet data yet" in r.data
    assert c.get("/api/heard").get_json()["available"] is False
    assert c.get("/bulletins").status_code == 200              # rest of the app unaffected


def test_empty_file_without_table_is_also_unavailable(db_path, tmp_path):
    p = tmp_path / "empty.db"; sqlite3.connect(p).close()
    c = create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": str(p)}).test_client()
    assert b"No heard-packet data yet" in c.get("/heard").data


def test_heard_is_live_through_the_remote_service(db_path, heard_db):
    shack = create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": str(heard_db), "MODE": "api",
                        "AUTH_PASSWORD": "link"})
    srv = make_server("127.0.0.1", 0, shack, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        colo = create_app({"REMOTE_URL": f"http://127.0.0.1:{srv.server_port}", "REMOTE_PASSWORD": "link",
                           "DB_PATH": "/nonexistent", "HEARD_DB_PATH": "/nonexistent"}).test_client()
        assert b"Meet at 15:00" in colo.get("/heard").data
        assert b"just heard this" not in colo.get("/heard").data
        c = sqlite3.connect(heard_db)                           # listener logs a new packet
        c.execute("INSERT INTO heard (source, type, text) VALUES ('W0NEW','StatusReport','>just heard this')")
        c.commit(); c.close()
        page = colo.get("/heard?source=w0new").get_data(as_text=True)
        assert "just heard this" in page and "W0NEW" in page    # on the very next reload
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- several channels

BBS_STYLE_SCHEMA = """   -- exactly what the patched BBS's heard.py creates: no channel column
CREATE TABLE heard (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    source TEXT, destination TEXT, path TEXT, type TEXT, addressee TEXT, text TEXT, raw BLOB);
"""


@pytest.fixture
def two_dbs(tmp_path):
    bbs, rf = tmp_path / "heard.db", tmp_path / "heard_144390.db"
    c = sqlite3.connect(bbs); c.executescript(BBS_STYLE_SCHEMA)
    c.executemany("INSERT INTO heard (timestamp, source, type, addressee, text) VALUES (?,?,?,?,?)", [
        ("2026-12-08 15:00:00", "N0CALL-7", "Message", "BBS", "L"),
        ("2026-12-08 15:10:00", "K0ABC-9", "Message", "BBS", "P hi")])
    c.commit(); c.close()
    c = sqlite3.connect(rf); c.executescript(hl.SCHEMA)
    c.executemany("INSERT INTO heard (timestamp, source, type, text, channel) VALUES (?,?,?,?,?)", [
        ("2026-12-08 15:05:00", "W0WX", "InformationField", "_weather", "144.390"),
        ("2026-12-08 15:15:00", "KD0POS", "PositionReport", "!4155.00N/09337.00W>", "144.390"),
        ("2026-12-08 15:20:00", "N0CALL-7", "PositionReport", "!4150.00N/09330.00W>", "144.390")])
    c.commit(); c.close()
    return bbs, rf


def client_for(db_path, spec):
    return create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": spec}).test_client()


def test_two_channels_are_one_stream_newest_first(db_path, two_dbs):
    bbs, rf = two_dbs
    c = client_for(db_path, f"145.610={bbs},144.390={rf}")
    d = c.get("/api/heard").get_json()
    assert d["total"] == 5
    assert [(r["source"], r["channel"]) for r in d["items"]] == [
        ("N0CALL-7", "144.390"), ("KD0POS", "144.390"), ("K0ABC-9", "145.610"),
        ("W0WX", "144.390"), ("N0CALL-7", "145.610")]
    assert c.get("/api/heard?channel=145.610").get_json()["total"] == 2
    assert c.get("/api/heard?channel=144.390&type=PositionReport").get_json()["total"] == 2
    assert c.get("/api/heard?source=n0call").get_json()["total"] == 2          # same station, both channels
    st = c.get("/api/heard/stats").get_json()
    assert st["total"] == 5 and st["channels"] == [{"channel": "144.390", "n": 3}, {"channel": "145.610", "n": 2}]


def test_channel_dropdown_and_column_only_when_several(db_path, two_dbs):
    bbs, rf = two_dbs
    html = client_for(db_path, f"145.610={bbs},144.390={rf}").get("/heard").get_data(as_text=True)
    assert "All channels" in html and "<th>Channel</th>" in html
    single = client_for(db_path, f"145.610={bbs}").get("/heard").get_data(as_text=True)
    assert "All channels" not in single and "<th>#</th>" in single


def test_missing_second_database_is_skipped_not_fatal(db_path, two_dbs, tmp_path):
    bbs, _ = two_dbs
    c = client_for(db_path, f"145.610={bbs},144.390={tmp_path / 'not_created_yet.db'}")
    assert c.get("/heard").status_code == 200
    assert c.get("/api/heard").get_json()["total"] == 2


def test_database_without_heard_table_is_skipped(db_path, two_dbs, tmp_path):
    bbs, _ = two_dbs
    empty = tmp_path / "empty.db"; sqlite3.connect(empty).close()
    assert client_for(db_path, f"a={empty},b={bbs}").get("/api/heard").get_json()["total"] == 2


def test_spec_parsing_and_label_sanitising():
    from aprs_web.db import heard_sources
    assert heard_sources("/data/heard.db") == [("", "/data/heard.db")]
    assert heard_sources("/data/a=b/heard.db") == [("", "/data/a=b/heard.db")]      # '=' inside a path
    assert heard_sources("145.610=/x/h.db, 144.390=/y/h.db") == [("145.610", "/x/h.db"), ("144.390", "/y/h.db")]
    assert heard_sources("ev'il\"; DROP=/x/h.db")[0][0] == "ev_il__ DROP"


def test_hostile_label_cannot_break_sql(db_path, two_dbs):
    bbs, _ = two_dbs
    d = client_for(db_path, f"x'); DROP TABLE heard;--={bbs}").get("/api/heard").get_json()
    assert d["total"] == 2 and d["items"][0]["channel"].startswith("x_")


def test_channels_work_through_the_remote_service(db_path, two_dbs):
    bbs, rf = two_dbs
    shack = create_app({"DB_PATH": str(db_path), "HEARD_DB_PATH": f"145.610={bbs},144.390={rf}", "MODE": "api"})
    srv = make_server("127.0.0.1", 0, shack, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        colo = create_app({"REMOTE_URL": f"http://127.0.0.1:{srv.server_port}", "DB_PATH": "/x", "HEARD_DB_PATH": "/x"}).test_client()
        html = colo.get("/heard?channel=144.390").get_data(as_text=True)
        assert "KD0POS" in html and "K0ABC-9" not in html and "All channels" in html
    finally:
        srv.shutdown()


def test_header_stats_follow_the_channel_filter(db_path, two_dbs):
    bbs, rf = two_dbs
    c = client_for(db_path, f"145.610={bbs},144.390={rf}")
    rf_only = c.get("/api/heard/stats?channel=144.390").get_json()
    assert rf_only["total"] == 3 and {r["call"] for r in rf_only["top_sources_24h"]} <= {"W0WX", "KD0POS", "N0CALL-7"}
    assert len(rf_only["channels"]) == 2                       # dropdown still lists every channel
    assert c.get("/api/heard/stats").get_json()["total"] == 5
