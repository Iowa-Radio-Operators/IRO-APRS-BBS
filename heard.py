"""Log every frame the radio hears to heard.db.

aprs.db keeps only what is addressed to the BBS. This module keeps *everything*
the TNC delivers (positions, status, bulletins, messages between other stations,
telemetry, ...) in a separate SQLite file so it can be reviewed later, e.g. by the
web viewer.

Design rules, because this runs inside the live BBS:
  * log_frame() never raises and never blocks. It only puts the raw frame on a
    bounded in-memory queue; if the queue is full the frame is dropped, not the BBS.
  * Decoding and all SQLite work happen on a background thread, so replies to
    users are never delayed by logging.
  * Any logging failure is printed and swallowed. The BBS keeps running.
  * Disable entirely with HEARD_ENABLED = False in config.ini.
"""
import atexit
import queue
import sqlite3
import threading
import time

import aprs

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS heard (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,   -- UTC, like the BBS tables
    source TEXT,
    destination TEXT,
    path TEXT,
    type TEXT,
    addressee TEXT,       -- only for APRS messages
    text TEXT,            -- message text, or the full info field for other types
    raw BLOB
);
CREATE INDEX IF NOT EXISTS idx_heard_timestamp ON heard(timestamp);
CREATE INDEX IF NOT EXISTS idx_heard_source ON heard(source);
"""

_queue = queue.Queue(maxsize=2000)
_stop = threading.Event()
_thread = None
_dropped = 0


# ------------------------------------------------------------------ public

def start():
    """Start the background writer. Safe to call once at startup."""
    global _thread
    if not config.HEARD_ENABLED:
        print("Heard-packet logging is disabled (HEARD_ENABLED = False).")
        return
    if _thread is not None:
        return
    _thread = threading.Thread(target=_writer, name="heard-writer", daemon=True)
    _thread.start()
    atexit.register(stop)
    print(f"Logging all heard packets to {config.HEARD_DB_PATH}")


def stop():
    """Flush what is queued and stop (called automatically at exit)."""
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=3)


def log_frame(frame):
    """Queue one received frame for logging. Never raises, never blocks."""
    global _dropped
    if _thread is None:
        return
    try:
        _queue.put_nowait(bytes(frame))
    except queue.Full:
        _dropped += 1
    except Exception:
        pass


# ---------------------------------------------------------------- decoding

def _text(b):
    s = b.decode("utf-8", errors="replace") if isinstance(b, (bytes, bytearray)) else str(b)
    return "".join(c if c.isprintable() else "·" for c in s)


def _call(addr, star=False):
    cs = addr.callsign.decode("ascii", "replace") if isinstance(addr.callsign, bytes) else str(addr.callsign)
    s = f"{cs}-{addr.ssid}" if addr.ssid else cs
    return s + ("*" if star and getattr(addr, "digi", False) else "")


def _decode(data):
    rec = {"source": None, "destination": None, "path": "", "type": "UNDECODED",
           "addressee": None, "text": _text(data), "raw": data}
    try:
        f = aprs.APRSFrame.from_bytes(data)
        info = f.info
        rec.update(source=_call(f.source), destination=_call(f.destination),
                   path=",".join(_call(p, star=True) for p in f.path),
                   type=type(info).__name__)
        if isinstance(info, aprs.Message):
            rec["addressee"] = _text(info.addressee).strip()
            rec["text"] = _text(info.text)
        else:
            rec["text"] = _text(bytes(info))
    except Exception:
        pass            # keep it as UNDECODED with the raw bytes
    return rec


# ----------------------------------------------------------------- storage

class _Store:
    """Batches commits (about every 2 s / 50 rows) to be gentle on SD cards."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=10)
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self.pending, self.last_commit = 0, time.monotonic()

    def add(self, rec):
        self.conn.execute(
            "INSERT INTO heard (source, destination, path, type, addressee, text, raw) "
            "VALUES (:source, :destination, :path, :type, :addressee, :text, :raw)", rec)
        self.pending += 1
        if self.pending >= 50 or time.monotonic() - self.last_commit >= 2:
            self.flush()

    def flush(self):
        if self.pending:
            self.conn.commit()
            self.pending = 0
        self.last_commit = time.monotonic()

    def prune(self, days):
        self.conn.execute("DELETE FROM heard WHERE timestamp < datetime('now', ?)", (f"-{int(days)} days",))
        self.conn.commit()

    def close(self):
        try:
            self.flush()
        finally:
            self.conn.close()


def _writer():
    global _dropped
    store, last_prune, last_warn = None, 0.0, 0.0
    while not (_stop.is_set() and _queue.empty()):
        if store is None:
            try:
                store = _Store(config.HEARD_DB_PATH)
            except sqlite3.Error as exc:
                print(f"[heard] cannot open {config.HEARD_DB_PATH}: {exc}; retrying in 30s")
                if _stop.wait(30):
                    return
                continue
        try:
            raw = _queue.get(timeout=1)
        except queue.Empty:
            raw = None
        try:
            if raw is None:
                store.flush()
            else:
                store.add(_decode(raw))
            if config.HEARD_RETENTION_DAYS and time.monotonic() - last_prune > 3600:
                store.prune(config.HEARD_RETENTION_DAYS)
                last_prune = time.monotonic()
        except sqlite3.Error as exc:
            print(f"[heard] database error: {exc}; reopening")
            try:
                store.close()
            except sqlite3.Error:
                pass
            store = None
        except Exception as exc:
            print(f"[heard] error: {exc}")
        if _dropped and time.monotonic() - last_warn > 60:
            print(f"[heard] WARNING: {_dropped} frames dropped (logging could not keep up)")
            _dropped, last_warn = 0, time.monotonic()
    if store is not None:
        try:
            store.close()
        except sqlite3.Error:
            pass
