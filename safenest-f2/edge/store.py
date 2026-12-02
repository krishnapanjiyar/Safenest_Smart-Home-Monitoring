"""Edge SQLite file (design 3.8): local_devices, outbox, local_events.

Outbox rules (4.5): messages leave in the order they were written; the
gateway keeps at most 24 hours of unsent data and drops the oldest first.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS local_devices (
  device_id TEXT PRIMARY KEY, room_id TEXT, type TEXT, state TEXT, last_seen REAL, signal_dbm REAL, battery REAL);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL, payload TEXT NOT NULL, qos INTEGER DEFAULT 1,
  created_at REAL NOT NULL, sent_at REAL);
CREATE INDEX IF NOT EXISTS outbox_unsent ON outbox(sent_at, id);
CREATE TABLE IF NOT EXISTS local_events (
  event_id TEXT PRIMARY KEY, device_id TEXT, ts TEXT, label TEXT, description TEXT, level_db REAL, created_at REAL);
"""


class EdgeDB:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    def x(self, sql: str, args: tuple = ()):
        with self.lock:
            return self.db.execute(sql, args)

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()


class Outbox:
    MAX_AGE_SEC = 24 * 3600

    def __init__(self, db: EdgeDB, clock=time.time):
        self.db = db
        self.clock = clock

    def put(self, topic: str, payload: dict, qos: int = 1) -> int:
        cur = self.db.x("INSERT INTO outbox(topic,payload,qos,created_at) VALUES(?,?,?,?)",
                        (topic, json.dumps(payload), qos, self.clock()))
        return cur.lastrowid

    def next_batch(self, n: int = 50) -> list[dict]:
        self.prune()
        rows = self.db.q("SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY id LIMIT ?", (n,))
        return [{"id": r["id"], "topic": r["topic"], "payload": json.loads(r["payload"]), "qos": r["qos"]} for r in rows]

    def mark_sent(self, ids: list[int]) -> None:
        if ids:
            self.db.x(f"UPDATE outbox SET sent_at=? WHERE id IN ({','.join('?' * len(ids))})", (self.clock(), *ids))
            # sent rows are not needed any more; keep the file small
            self.db.x("DELETE FROM outbox WHERE sent_at IS NOT NULL AND sent_at < ?", (self.clock() - 3600,))

    def size(self) -> int:
        return self.db.q("SELECT count(*) AS n FROM outbox WHERE sent_at IS NULL")[0]["n"]

    def prune(self) -> int:
        """Drop unsent data older than 24 hours, oldest first."""
        cur = self.db.x("DELETE FROM outbox WHERE sent_at IS NULL AND created_at < ?", (self.clock() - self.MAX_AGE_SEC,))
        return cur.rowcount


class LocalEvents:
    def __init__(self, db: EdgeDB, clock=time.time):
        self.db = db
        self.clock = clock

    def add(self, ev: dict) -> None:
        self.db.x("INSERT OR IGNORE INTO local_events(event_id,device_id,ts,label,description,level_db,created_at) "
                  "VALUES(?,?,?,?,?,?,?)", (ev["eventId"], ev["deviceId"], ev["ts"], ev.get("label"),
                                            ev.get("description"), ev.get("level_db"), self.clock()))
        self.db.x("DELETE FROM local_events WHERE created_at < ?", (self.clock() - 24 * 3600,))

    def recent(self, n: int = 20) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM local_events ORDER BY created_at DESC LIMIT ?", (n,))]


class LocalDevices:
    def __init__(self, db: EdgeDB, clock=time.time):
        self.db = db
        self.clock = clock

    def seen(self, device_id: str, state: str = "online", signal: float | None = None, battery: float | None = None):
        self.db.x("INSERT INTO local_devices(device_id,state,last_seen,signal_dbm,battery) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(device_id) DO UPDATE SET state=excluded.state, last_seen=excluded.last_seen, "
                  "signal_dbm=coalesce(excluded.signal_dbm, signal_dbm), battery=coalesce(excluded.battery, battery)",
                  (device_id, state, self.clock(), signal, battery))

    def all(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM local_devices ORDER BY device_id")]
