import sqlite3

from aprs_web import create_app


def test_pages_render(client):
    for url in ("/", "/bulletins", "/messages", "/mailbox/K0ABC", "/healthz"):
        assert client.get(url).status_code == 200, url


def test_bulletins_newest_first_and_paginated(client):
    data = client.get("/api/bulletins").get_json()
    assert data["total"] == 4
    assert [b["poster"] for b in data["items"]] == ["W0XYZ", "K0ABC"]  # per_page=2
    page2 = client.get("/api/bulletins?page=2").get_json()
    assert [b["poster"] for b in page2["items"]] == ["N0CALL", "N0CALL"]


def test_urgent_covers_type_and_text_prefix(client):
    data = client.get("/api/bulletins?urgent=1&page=1").get_json()
    assert data["total"] == 2
    assert {b["poster"] for b in data["items"]} == {"K0ABC", "W0XYZ"}


def test_poster_filter_ignores_ssid_and_case(client):
    assert client.get("/api/bulletins?poster=n0call-7").get_json()["total"] == 2


def test_search_treats_wildcards_literally(client):
    assert client.get("/api/bulletins?q=%25").get_json()["total"] == 1   # '%'
    assert client.get("/api/bulletins?q=_").get_json()["total"] == 1     # '_'


def test_sql_injection_is_inert(client):
    r = client.get("/api/messages?sender=x'%20OR%201=1--")
    assert r.get_json()["total"] == 0


def test_mailbox_in_out_all(client):
    def total(box):
        return client.get(f"/api/messages?involving=k0abc-9&box={box}").get_json()["total"]
    assert (total("in"), total("out"), total("all")) == (2, 1, 3)


def test_html_is_escaped(client):
    html = client.get("/bulletins?q=bold").get_data(as_text=True)
    assert "&lt;b&gt;bold&lt;/b&gt;" in html and "<b>bold</b>" not in html


def test_timestamps_shown_in_local_time(client):
    # 15:00 UTC on 2026-12-08 is 09:00 CST
    assert "2026-12-08 09:00" in client.get("/bulletins?poster=n0call").get_data(as_text=True)


def test_database_is_opened_read_only(app):
    with app.app_context():
        from aprs_web import db
        try:
            db.get_conn().execute("INSERT INTO bulletins (text, poster) VALUES ('x','y')")
            raise AssertionError("write succeeded")
        except sqlite3.OperationalError:
            pass


def test_missing_database_gives_503(tmp_path):
    app = create_app({"DB_PATH": str(tmp_path / "nope.db"), "TESTING": False})
    r = app.test_client().get("/bulletins")
    assert r.status_code == 503 and b"Database unavailable" in r.data


def test_basic_auth(db_path):
    app = create_app({"DB_PATH": str(db_path), "AUTH_PASSWORD": "s3cret", "AUTH_USER": "viewer"})
    c = app.test_client()
    assert c.get("/").status_code == 401
    assert c.get("/healthz").status_code == 200
    import base64
    ok = {"Authorization": "Basic " + base64.b64encode(b"viewer:s3cret").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"viewer:nope").decode()}
    assert c.get("/", headers=ok).status_code == 200
    assert c.get("/", headers=bad).status_code == 401
