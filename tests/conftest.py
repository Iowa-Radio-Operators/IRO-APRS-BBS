import sqlite3

import pytest

from aprs_web import create_app

# Identical to init_db() in TheCommsChannel/TC2-APRS-BBS database.py
SCHEMA = """
CREATE TABLE bulletins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    poster TEXT NOT NULL,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    type TEXT DEFAULT 'normal'
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    text TEXT NOT NULL,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
);
"""


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "aprs.db"
    c = sqlite3.connect(path)
    c.executescript(SCHEMA)
    c.executemany(
        "INSERT INTO bulletins (text, poster, timestamp, type) VALUES (?,?,?,?)",
        [
            ("Checkpoint 3 operational", "N0CALL", "2026-12-08 15:00:00", "normal"),
            ("URGENT: Highway 12 closed", "K0ABC", "2026-12-08 16:00:00", "normal"),  # how PU stores it
            ("Flagged urgent by type", "W0XYZ", "2026-12-08 17:00:00", "urgent"),
            ("100% sure <b>bold</b> test_", "N0CALL", "2026-12-07 12:00:00", "normal"),
        ],
    )
    c.executemany(
        "INSERT INTO messages (sender, recipient, text, timestamp) VALUES (?,?,?,?)",
        [
            ("N0CALL", "K0ABC", "Meet at trailhead 15:00", "2026-12-08 15:30:00"),
            ("K0ABC", "N0CALL", "Copy that", "2026-12-08 15:45:00"),
            ("W0XYZ", "K0ABC", "Radio check", "2026-12-08 18:00:00"),
        ],
    )
    c.commit()
    c.close()
    return path


@pytest.fixture
def app(db_path):
    return create_app({"DB_PATH": str(db_path), "DISPLAY_TZ": "America/Chicago",
                       "PER_PAGE": 2, "TESTING": True})


@pytest.fixture
def client(app):
    return app.test_client()
