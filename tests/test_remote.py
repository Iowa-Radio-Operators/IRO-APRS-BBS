"""Viewer in remote mode talking to a real shack-side API server over HTTP."""
import base64
import sqlite3
import threading

import pytest
from werkzeug.serving import make_server

from aprs_web import create_app


@pytest.fixture
def shack(db_path):
    """The shack-side data service: TC2_MODE=api, password protected, real socket."""
    app = create_app({"DB_PATH": str(db_path), "MODE": "api",
                      "AUTH_USER": "viewer", "AUTH_PASSWORD": "link-secret"})
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def colo(shack):
    app = create_app({"REMOTE_URL": shack, "REMOTE_USER": "viewer",
                      "REMOTE_PASSWORD": "link-secret", "DB_PATH": "/nonexistent.db",
                      "PER_PAGE": 50})
    return app.test_client()


def test_pages_render_from_remote_data(colo):
    for url in ("/", "/bulletins", "/messages", "/mailbox/k0abc-1", "/healthz"):
        assert colo.get(url).status_code == 200, url
    assert "Highway 12" in colo.get("/bulletins?urgent=1").get_data(as_text=True)


def test_new_rows_appear_on_next_reload(colo, db_path):
    assert b"fresh bulletin" not in colo.get("/bulletins").data
    conn = sqlite3.connect(db_path)          # the BBS writing while viewer is running
    conn.execute("INSERT INTO bulletins (text, poster) VALUES ('fresh bulletin', 'N0CALL')")
    conn.execute("INSERT INTO messages (sender, recipient, text) VALUES ('W0XYZ','N0CALL','fresh message')")
    conn.commit(); conn.close()
    assert b"fresh bulletin" in colo.get("/bulletins").data
    assert b"fresh message" in colo.get("/mailbox/N0CALL?box=in").data
    assert b"fresh message" in colo.get("/").data


def test_filters_and_paging_pass_through(colo):
    assert b"Checkpoint 3" in colo.get("/bulletins?poster=n0call-4&q=checkpoint").data
    assert b"Radio check" not in colo.get("/mailbox/K0ABC?box=out").data
    assert b"Radio check" in colo.get("/mailbox/K0ABC?box=in").data


def test_shack_service_serves_json_only_and_requires_auth(shack):
    import urllib.error, urllib.request
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(shack + "/api/stats")
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as e:     # HTML UI is not exposed in api mode
        req = urllib.request.Request(shack + "/bulletins", headers={
            "Authorization": "Basic " + base64.b64encode(b"viewer:link-secret").decode()})
        urllib.request.urlopen(req)
    assert e.value.code == 404


def test_wrong_credentials_give_503_not_a_crash(shack):
    app = create_app({"REMOTE_URL": shack, "REMOTE_PASSWORD": "wrong", "DB_PATH": "/x.db"})
    r = app.test_client().get("/bulletins")
    assert r.status_code == 503 and b"Could not reach the BBS data service" in r.data


def test_unreachable_shack_gives_503(tmp_path):
    app = create_app({"REMOTE_URL": "http://127.0.0.1:1", "REMOTE_TIMEOUT": 1,
                      "DB_PATH": str(tmp_path / "x.db")})
    assert app.test_client().get("/").status_code == 503


def test_bad_config_is_rejected():
    with pytest.raises(ValueError):
        create_app({"REMOTE_URL": "file:///etc/passwd"})
    with pytest.raises(ValueError):
        create_app({"MODE": "api", "REMOTE_URL": "http://x"})
