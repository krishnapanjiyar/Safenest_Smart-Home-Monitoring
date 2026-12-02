"""Device data access.

The device manager owns the meaning of four data objects (design 3.8,
Table 32) but the data management component (F4) stores them. `Store` is the
interface. Two implementations:

* SqliteStore - a local SQLite file. Default, so the component runs and is
  tested on its own. The tables mirror Table 32 field for field.
* F4Store (f4_gateway.py) - calls the F4 data access API (P4, P5, P6, P11,
  P16, P20 of Table 48). Selected with DATA_BACKEND=f4.

All records use camelCase keys, the same as the API.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Protocol

from .errors import conflict
from .util import iso

LIVE = ("online", "degraded")
INFLIGHT = ("sent", "retrying")


class Store(Protocol):
    async def get_house(self, house_id: str) -> dict | None: ...
    async def list_rooms(self, house_id: str) -> list[dict]: ...
    async def get_room(self, room_id: str) -> dict | None: ...
    async def next_device_id(self) -> str: ...
    async def create_device(self, d: dict) -> dict: ...
    async def get_device(self, device_id: str) -> dict | None: ...
    async def device_by_serial(self, serial: str) -> dict | None: ...
    async def list_devices(self, house_id: str | None, status: str | None = None, room_id: str | None = None,
                           type_: str | None = None, page: int = 1, size: int = 50) -> tuple[list[dict], int]: ...
    async def update_device(self, device_id: str, fields: dict, expected_version: int | None = None) -> dict: ...
    async def delete_device_record(self, device_id: str) -> None: ...
    async def live_devices(self) -> list[dict]: ...
    async def save_config(self, c: dict) -> dict: ...
    async def latest_config(self, device_id: str) -> dict | None: ...
    async def get_config(self, device_id: str, version: int) -> dict | None: ...
    async def list_configs(self, device_id: str) -> list[dict]: ...
    async def set_config_state(self, device_id: str, version: int, state: str, applied_at: str | None = None) -> None: ...
    async def save_command(self, c: dict) -> dict: ...
    async def get_command(self, command_id: str) -> dict | None: ...
    async def update_command(self, command_id: str, fields: dict) -> dict: ...
    async def running_command(self, device_id: str, now: str) -> dict | None: ...
    async def list_commands(self, device_id: str, limit: int = 20) -> list[dict]: ...
    async def inflight_commands(self) -> list[dict]: ...
    async def save_telemetry(self, t: dict) -> None: ...
    async def telemetry_series(self, device_id: str, frm: str | None, to: str | None, limit: int = 2000) -> list[dict]: ...
    async def audit(self, user_id: str, action: str, entity: str, house_id: str | None, details: dict | None = None) -> None: ...
    async def list_audit(self, house_id: str | None = None, limit: int = 50) -> list[dict]: ...
    async def idem_get(self, scope: str) -> dict | None: ...
    async def idem_put(self, scope: str, response: dict) -> None: ...
    async def ping(self) -> bool: ...


SCHEMA = """
CREATE TABLE IF NOT EXISTS houses (house_id TEXT PRIMARY KEY, name TEXT, timezone TEXT DEFAULT 'America/Los_Angeles');
CREATE TABLE IF NOT EXISTS rooms (
  room_id TEXT PRIMARY KEY, house_id TEXT NOT NULL REFERENCES houses(house_id),
  name TEXT, room_type TEXT, camera_allowed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS devices (
  device_id TEXT PRIMARY KEY, house_id TEXT NOT NULL REFERENCES houses(house_id), room_id TEXT,
  type TEXT NOT NULL, model TEXT, serial TEXT UNIQUE NOT NULL, name TEXT, wifi_ssid TEXT,
  status TEXT NOT NULL DEFAULT 'registered', last_seen TEXT, firmware TEXT, target_firmware TEXT,
  applied_version INTEGER DEFAULT 0, cred_username TEXT, cred_key_hash TEXT,
  pos_x INTEGER, pos_y INTEGER, version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT, closed_at TEXT, close_reason TEXT);
CREATE INDEX IF NOT EXISTS devices_house_status ON devices(house_id, status);
CREATE TABLE IF NOT EXISTS device_configs (
  config_id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL REFERENCES devices(device_id),
  version INTEGER NOT NULL, params TEXT NOT NULL, state TEXT NOT NULL, changed_by TEXT, diff TEXT,
  created_at TEXT, applied_at TEXT, UNIQUE(device_id, version));
CREATE TABLE IF NOT EXISTS command_log (
  command_id TEXT PRIMARY KEY, house_id TEXT, device_id TEXT, cmd TEXT, args TEXT, status TEXT,
  attempts INTEGER, sent_at TEXT, ack_at TEXT, result TEXT, expires_at TEXT, created_by TEXT,
  config_version INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS command_device ON command_log(device_id, created_at);
CREATE TABLE IF NOT EXISTS device_telemetry (
  id INTEGER PRIMARY KEY AUTOINCREMENT, house_id TEXT, device_id TEXT, ts TEXT, state TEXT,
  signal_dbm REAL, cpu REAL, battery REAL, firmware TEXT, config_version INTEGER, extra TEXT);
CREATE INDEX IF NOT EXISTS telemetry_device_ts ON device_telemetry(device_id, ts);
CREATE TABLE IF NOT EXISTS audit_logs (
  log_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, action TEXT, entity TEXT, house_id TEXT,
  details TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS idempotency (scope TEXT PRIMARY KEY, response TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER);
"""

_DEV = {
    "device_id": "deviceId", "house_id": "houseId", "room_id": "roomId", "type": "type", "model": "model",
    "serial": "serial", "name": "name", "wifi_ssid": "wifiSsid", "status": "status", "last_seen": "lastSeen",
    "firmware": "firmware", "target_firmware": "targetFirmware", "applied_version": "appliedVersion",
    "cred_username": "credUsername", "cred_key_hash": "credKeyHash", "pos_x": "posX", "pos_y": "posY",
    "version": "version", "created_at": "createdAt", "closed_at": "closedAt", "close_reason": "closeReason",
}
_DEV_REV = {v: k for k, v in _DEV.items()}
_CMD = {
    "command_id": "commandId", "house_id": "houseId", "device_id": "deviceId", "cmd": "cmd", "args": "args",
    "status": "status", "attempts": "attempts", "sent_at": "sentAt", "ack_at": "ackAt", "result": "result",
    "expires_at": "expiresAt", "created_by": "createdBy", "config_version": "configVersion",
    "created_at": "createdAt",
}
_CMD_REV = {v: k for k, v in _CMD.items()}
_CMD_JSON = ("args", "result")


def _dev(row: sqlite3.Row | None) -> dict | None:
    return None if row is None else {_DEV[k]: row[k] for k in row.keys()}


def _cmd(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    out = {_CMD[k]: row[k] for k in row.keys()}
    for k in _CMD_JSON:
        out[k] = json.loads(out[k]) if out[k] else None
    return out


def _cfg(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {
        "configId": row["config_id"], "deviceId": row["device_id"], "version": row["version"],
        "params": json.loads(row["params"]), "state": row["state"], "changedBy": row["changed_by"],
        "diff": json.loads(row["diff"]) if row["diff"] else {}, "createdAt": row["created_at"],
        "appliedAt": row["applied_at"],
    }


class SqliteStore:
    """Local store. One connection guarded by a lock; fine for one service process."""

    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        rows = self._q(sql, args)
        return rows[0] if rows else None

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ------------------------------------------------------------ houses, rooms
    async def upsert_house(self, house_id: str, name: str) -> None:
        self._x("INSERT INTO houses(house_id,name) VALUES(?,?) ON CONFLICT(house_id) DO UPDATE SET name=excluded.name",
                (house_id, name))

    async def upsert_room(self, room_id: str, house_id: str, name: str, room_type: str, camera_allowed: bool) -> None:
        self._x("INSERT INTO rooms(room_id,house_id,name,room_type,camera_allowed) VALUES(?,?,?,?,?) "
                "ON CONFLICT(room_id) DO UPDATE SET name=excluded.name, room_type=excluded.room_type, "
                "camera_allowed=excluded.camera_allowed",
                (room_id, house_id, name, room_type, int(camera_allowed)))

    async def get_house(self, house_id: str) -> dict | None:
        r = self._one("SELECT * FROM houses WHERE house_id=?", (house_id,))
        return None if r is None else {"houseId": r["house_id"], "name": r["name"], "timezone": r["timezone"]}

    async def list_houses(self) -> list[dict]:
        return [{"houseId": r["house_id"], "name": r["name"]} for r in self._q("SELECT * FROM houses ORDER BY house_id")]

    def _room(self, r: sqlite3.Row) -> dict:
        return {"roomId": r["room_id"], "houseId": r["house_id"], "name": r["name"],
                "roomType": r["room_type"], "cameraAllowed": bool(r["camera_allowed"])}

    async def list_rooms(self, house_id: str) -> list[dict]:
        return [self._room(r) for r in self._q("SELECT * FROM rooms WHERE house_id=? ORDER BY room_id", (house_id,))]

    async def get_room(self, room_id: str) -> dict | None:
        r = self._one("SELECT * FROM rooms WHERE room_id=?", (room_id,))
        return None if r is None else self._room(r)

    # ------------------------------------------------------------ devices (P5)
    async def next_device_id(self) -> str:
        with self._lock:
            self._db.execute("INSERT INTO counters(name,value) VALUES('device',2210) ON CONFLICT(name) DO NOTHING")
            while True:
                v = self._db.execute(
                    "UPDATE counters SET value=value+1 WHERE name='device' RETURNING value").fetchone()[0]
                did = f"D-{v - 1}"
                if not self._db.execute("SELECT 1 FROM devices WHERE device_id=?", (did,)).fetchone():
                    return did

    async def create_device(self, d: dict) -> dict:
        row = {_DEV_REV[k]: v for k, v in d.items() if k in _DEV_REV}
        row.setdefault("created_at", iso())
        cols = ",".join(row)
        try:
            self._x(f"INSERT INTO devices({cols}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        except sqlite3.IntegrityError as e:
            raise conflict("Serial or device id already used", serial=d.get("serial")) from e
        return await self.get_device(d["deviceId"])  # type: ignore[return-value]

    async def get_device(self, device_id: str) -> dict | None:
        return _dev(self._one("SELECT * FROM devices WHERE device_id=?", (device_id,)))

    async def device_by_serial(self, serial: str) -> dict | None:
        return _dev(self._one("SELECT * FROM devices WHERE serial=?", (serial,)))

    async def list_devices(self, house_id, status=None, room_id=None, type_=None, page=1, size=50):
        conds, args = [], []
        if house_id:
            conds.append("house_id=?"); args.append(house_id)
        if status:
            conds.append("status=?"); args.append(status)
        else:
            conds.append("status!='closed'")
        if room_id:
            conds.append("room_id=?"); args.append(room_id)
        if type_:
            conds.append("type=?"); args.append(type_)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        total = self._one(f"SELECT count(*) AS n FROM devices{where}", tuple(args))["n"]
        rows = self._q(f"SELECT * FROM devices{where} ORDER BY device_id LIMIT ? OFFSET ?",
                       tuple(args) + (size, (page - 1) * size))
        return [_dev(r) for r in rows], total

    async def update_device(self, device_id: str, fields: dict, expected_version: int | None = None) -> dict:
        row = {_DEV_REV[k]: v for k, v in fields.items() if k in _DEV_REV and k not in ("deviceId", "version")}
        sets = [f"{k}=?" for k in row]
        args = list(row.values())
        if expected_version is not None:
            sets.append("version=version+1")
            n = self._x(f"UPDATE devices SET {','.join(sets)} WHERE device_id=? AND version=?",
                        tuple(args) + (device_id, expected_version))
            if n == 0:
                raise conflict("Old version: reload the device and repeat the change")
        elif sets:
            self._x(f"UPDATE devices SET {','.join(sets)} WHERE device_id=?", tuple(args) + (device_id,))
        return await self.get_device(device_id)  # type: ignore[return-value]

    async def delete_device_record(self, device_id: str) -> None:
        self._x("DELETE FROM device_configs WHERE device_id=?", (device_id,))
        self._x("DELETE FROM devices WHERE device_id=?", (device_id,))

    async def live_devices(self) -> list[dict]:
        return [_dev(r) for r in self._q("SELECT * FROM devices WHERE status IN ('online','degraded')")]

    # ------------------------------------------------------------ configs (P6)
    async def save_config(self, c: dict) -> dict:
        try:
            self._x("INSERT INTO device_configs(device_id,version,params,state,changed_by,diff,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (c["deviceId"], c["version"], json.dumps(c["params"]), c["state"], c.get("changedBy"),
                     json.dumps(c.get("diff") or {}), iso()))
        except sqlite3.IntegrityError as e:
            raise conflict("Config version already exists: reload and repeat") from e
        return await self.get_config(c["deviceId"], c["version"])  # type: ignore[return-value]

    async def latest_config(self, device_id: str) -> dict | None:
        return _cfg(self._one("SELECT * FROM device_configs WHERE device_id=? ORDER BY version DESC LIMIT 1",
                              (device_id,)))

    async def get_config(self, device_id: str, version: int) -> dict | None:
        return _cfg(self._one("SELECT * FROM device_configs WHERE device_id=? AND version=?", (device_id, version)))

    async def list_configs(self, device_id: str) -> list[dict]:
        return [_cfg(r) for r in self._q("SELECT * FROM device_configs WHERE device_id=? ORDER BY version DESC",
                                         (device_id,))]

    async def set_config_state(self, device_id, version, state, applied_at=None) -> None:
        self._x("UPDATE device_configs SET state=?, applied_at=coalesce(?, applied_at) WHERE device_id=? AND version=?",
                (state, applied_at, device_id, version))

    # ------------------------------------------------------------ commands (P20)
    async def save_command(self, c: dict) -> dict:
        row = {_CMD_REV[k]: (json.dumps(v) if k in _CMD_JSON and v is not None else v)
               for k, v in c.items() if k in _CMD_REV}
        row.setdefault("created_at", iso())
        try:
            self._x(f"INSERT INTO command_log({','.join(row)}) VALUES({','.join('?' * len(row))})",
                    tuple(row.values()))
        except sqlite3.IntegrityError:
            pass  # repeated commandId returns the existing record (P20)
        return await self.get_command(c["commandId"])  # type: ignore[return-value]

    async def get_command(self, command_id: str) -> dict | None:
        return _cmd(self._one("SELECT * FROM command_log WHERE command_id=?", (command_id,)))

    async def update_command(self, command_id: str, fields: dict) -> dict:
        row = {_CMD_REV[k]: (json.dumps(v) if k in _CMD_JSON and v is not None else v)
               for k, v in fields.items() if k in _CMD_REV}
        self._x(f"UPDATE command_log SET {','.join(f'{k}=?' for k in row)} WHERE command_id=?",
                tuple(row.values()) + (command_id,))
        return await self.get_command(command_id)  # type: ignore[return-value]

    async def running_command(self, device_id: str, now: str) -> dict | None:
        return _cmd(self._one(
            "SELECT * FROM command_log WHERE device_id=? AND status IN ('sent','retrying') AND expires_at>? "
            "AND cmd NOT IN ('applyConfig','wifiTest') ORDER BY created_at DESC LIMIT 1", (device_id, now)))

    async def list_commands(self, device_id: str, limit: int = 20) -> list[dict]:
        return [_cmd(r) for r in self._q(
            "SELECT * FROM command_log WHERE device_id=? ORDER BY created_at DESC LIMIT ?", (device_id, limit))]

    async def inflight_commands(self) -> list[dict]:
        return [_cmd(r) for r in self._q("SELECT * FROM command_log WHERE status IN ('sent','retrying')")]

    # ------------------------------------------------------------ telemetry (P11)
    async def save_telemetry(self, t: dict) -> None:
        self._x("INSERT INTO device_telemetry(house_id,device_id,ts,state,signal_dbm,cpu,battery,firmware,"
                "config_version,extra) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (t["houseId"], t["deviceId"], t["ts"], t.get("state"), t.get("signalDbm"), t.get("cpu"),
                 t.get("battery"), t.get("firmware"), t.get("configVersion"), json.dumps(t.get("extra") or {})))

    async def telemetry_series(self, device_id, frm, to, limit=2000):
        conds, args = ["device_id=?"], [device_id]
        if frm:
            conds.append("ts>=?"); args.append(frm)
        if to:
            conds.append("ts<=?"); args.append(to)
        rows = self._q(f"SELECT * FROM device_telemetry WHERE {' AND '.join(conds)} ORDER BY ts DESC LIMIT ?",
                       tuple(args) + (limit,))
        return [{"ts": r["ts"], "state": r["state"], "signalDbm": r["signal_dbm"], "battery": r["battery"],
                 "cpu": r["cpu"], "firmware": r["firmware"]} for r in reversed(rows)]

    # ------------------------------------------------------------ audit (P16)
    async def audit(self, user_id, action, entity, house_id, details=None) -> None:
        self._x("INSERT INTO audit_logs(user_id,action,entity,house_id,details,created_at) VALUES(?,?,?,?,?,?)",
                (user_id, action, entity, house_id, json.dumps(details or {}), iso()))

    async def list_audit(self, house_id=None, limit=50) -> list[dict]:
        q, args = "SELECT * FROM audit_logs", ()
        if house_id:
            q, args = q + " WHERE house_id=?", (house_id,)
        rows = self._q(q + " ORDER BY log_id DESC LIMIT ?", args + (limit,))
        return [{"userId": r["user_id"], "action": r["action"], "entity": r["entity"], "houseId": r["house_id"],
                 "details": json.loads(r["details"] or "{}"), "createdAt": r["created_at"]} for r in rows]

    # ------------------------------------------------------------ idempotency
    async def idem_get(self, scope: str) -> dict | None:
        r = self._one("SELECT response FROM idempotency WHERE scope=?", (scope,))
        return None if r is None else json.loads(r["response"])

    async def idem_put(self, scope: str, response: dict) -> None:
        self._x("INSERT OR REPLACE INTO idempotency(scope,response,created_at) VALUES(?,?,?)",
                (scope, json.dumps(response), iso()))

    async def ping(self) -> bool:
        return self._one("SELECT 1 AS ok")["ok"] == 1

    def close(self) -> None:
        self._db.close()

