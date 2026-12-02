"""F4Gateway: the device data stored through the data management API (Table 48).

Selected with DATA_BACKEND=f4. Table 30 rules: every call has a 2 s timeout,
reads get one retry, and a circuit breaker opens after 5 failures in 30 s and
stays open for 30 s. Failed writes raise UpstreamError (HTTP 502), because a
device must never exist in the broker without a record (section 2.4).

Endpoint map (Table 57: "Device manager -> Data management P5, P6, P11, P16, P20"):
  P3  GET   /houses/{id}                      get_house
  P4  GET   /houses/{id}/rooms                list_rooms, get_room
  P5  GET/POST /devices, GET/PUT /devices/{id} devices
  P6  GET/POST /device-configs, PATCH /device-configs/{id}
  P11 POST  /telemetry, GET /devices/{id}/telemetry
  P16 POST  /audit-logs
  P20 GET/POST /command-log, PATCH /command-log/{id}

Note: at the time of writing F4 implements P2, P3, P7, P10, P16-P19, P24.
P4, P5, P6, P11 and P20 are in the F4 design but not built yet, so the
default backend is the local SQLite store.
"""
from __future__ import annotations

import time
import uuid

import httpx

from .errors import ApiError, UpstreamError, conflict


class CircuitBreaker:
    def __init__(self, failures: int = 5, window: float = 30, open_for: float = 30):
        self.failures, self.window, self.open_for = failures, window, open_for
        self._fails: list[float] = []
        self._open_until = 0.0

    def allow(self) -> bool:
        return time.monotonic() >= self._open_until

    def ok(self) -> None:
        self._fails.clear()

    def fail(self) -> None:
        now = time.monotonic()
        self._fails = [t for t in self._fails if now - t < self.window] + [now]
        if len(self._fails) >= self.failures:
            self._open_until = now + self.open_for
            self._fails.clear()


class F4Store:
    def __init__(self, base_url: str, token: str, http: httpx.AsyncClient | None = None, timeout: float = 2.0):
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = http or httpx.AsyncClient()
        self.timeout = timeout
        self.breaker = CircuitBreaker()
        self._idem: dict[str, dict] = {}

    async def _call(self, method: str, path: str, *, json: dict | None = None, params: dict | None = None,
                    ok404: bool = False):
        if not self.breaker.allow():
            raise UpstreamError("Data management (F4) unavailable: circuit open")
        tries = 2 if method == "GET" else 1
        last: Exception | None = None
        for _ in range(tries):
            try:
                r = await self.http.request(method, self.base + path, json=json, params=params,
                                            headers=self.headers, timeout=self.timeout)
            except httpx.HTTPError as e:
                last = e
                self.breaker.fail()
                continue
            if r.status_code >= 500:
                last = Exception(f"F4 {r.status_code}")
                self.breaker.fail()
                continue
            self.breaker.ok()
            if r.status_code == 404 and ok404:
                return None
            if r.status_code == 409:
                raise conflict("Conflict reported by data management", f4=r.text[:200])
            if r.status_code >= 400:
                raise ApiError(r.status_code, f"Data management refused the call: {r.text[:200]}")
            return r.json() if r.content else None
        raise UpstreamError(f"Data management (F4) unavailable: {last}")

    # houses and rooms
    async def get_house(self, house_id):
        h = await self._call("GET", f"/houses/{house_id}", ok404=True)
        return None if h is None else {"houseId": h.get("house_id") or h.get("houseId"), "name": h.get("name")}

    async def list_rooms(self, house_id):
        res = await self._call("GET", f"/houses/{house_id}/rooms", ok404=True) or {}
        out = []
        for r in res.get("rooms", res.get("items", [])):
            out.append({"roomId": r.get("roomId") or r.get("room_id"), "houseId": house_id, "name": r.get("name"),
                        "roomType": (r.get("type") or r.get("roomType") or "").lower(),
                        "cameraAllowed": bool(r.get("cameraOn", r.get("camera_on", False)))})
        return out

    async def get_room(self, room_id):
        # P4 is per house; the device manager always knows the house when it asks.
        for hid in list(self._room_houses):
            for r in await self.list_rooms(hid):
                if r["roomId"] == room_id:
                    return r
        return None

    _room_houses: set[str] = set()

    # devices (P5)
    async def next_device_id(self):
        return f"D-{uuid.uuid4().hex[:6].upper()}"

    async def create_device(self, d):
        self._room_houses.add(d["houseId"])
        return await self._call("POST", "/devices", json=d)

    async def get_device(self, device_id):
        return await self._call("GET", f"/devices/{device_id}", ok404=True)

    async def device_by_serial(self, serial):
        res = await self._call("GET", "/devices", params={"serial": serial})
        items = (res or {}).get("items", [])
        return items[0] if items else None

    async def list_devices(self, house_id, status=None, room_id=None, type_=None, page=1, size=50):
        self._room_houses.add(house_id)
        params = {k: v for k, v in {"houseId": house_id, "status": status, "roomId": room_id, "type": type_,
                                    "page": page, "size": min(size, 200)}.items() if v is not None}
        res = await self._call("GET", "/devices", params=params) or {}
        return res.get("items", []), res.get("total", len(res.get("items", [])))

    async def update_device(self, device_id, fields, expected_version=None):
        body = dict(fields)
        if expected_version is not None:
            body["version"] = expected_version
        return await self._call("PUT", f"/devices/{device_id}", json=body)

    async def delete_device_record(self, device_id):
        await self._call("DELETE", f"/devices/{device_id}", params={"reason": "registration rolled back"}, ok404=True)

    async def live_devices(self):
        out = []
        for st in ("online", "degraded"):
            res = await self._call("GET", "/devices", params={"status": st, "size": 200}) or {}
            out += res.get("items", [])
        return out

    # configs (P6)
    async def save_config(self, c):
        return await self._call("POST", "/device-configs", json=c)

    async def list_configs(self, device_id):
        res = await self._call("GET", "/device-configs", params={"deviceId": device_id}) or {}
        return sorted(res.get("items", []), key=lambda c: -c["version"])

    async def latest_config(self, device_id):
        items = await self.list_configs(device_id)
        return items[0] if items else None

    async def get_config(self, device_id, version):
        return next((c for c in await self.list_configs(device_id) if c["version"] == version), None)

    async def set_config_state(self, device_id, version, state, applied_at=None):
        c = await self.get_config(device_id, version)
        if c:
            await self._call("PATCH", f"/device-configs/{c['configId']}", json={"state": state, "appliedAt": applied_at})

    # commands (P20)
    async def save_command(self, c):
        return await self._call("POST", "/command-log", json=c)

    async def get_command(self, command_id):
        res = await self._call("GET", "/command-log", params={"commandId": command_id}) or {}
        items = res.get("items", [])
        return items[0] if items else None

    async def update_command(self, command_id, fields):
        return await self._call("PATCH", f"/command-log/{command_id}", json=fields)

    async def running_command(self, device_id, now):
        for c in await self.list_commands(device_id, 20):
            if c["status"] in ("sent", "retrying") and c["expiresAt"] > now and c["cmd"] not in ("applyConfig", "wifiTest"):
                return c
        return None

    async def list_commands(self, device_id, limit=20):
        res = await self._call("GET", "/command-log", params={"deviceId": device_id, "size": limit}) or {}
        return res.get("items", [])

    async def inflight_commands(self):
        res = await self._call("GET", "/command-log", params={"status": "sent", "size": 200}) or {}
        return res.get("items", [])

    # telemetry (P11), audit (P16)
    async def save_telemetry(self, t):
        await self._call("POST", "/telemetry", json=t)

    async def telemetry_series(self, device_id, frm, to, limit=2000):
        res = await self._call("GET", f"/devices/{device_id}/telemetry",
                               params={k: v for k, v in {"from": frm, "to": to}.items() if v}) or {}
        return res.get("series", res.get("items", []))

    async def audit(self, user_id, action, entity, house_id, details=None):
        await self._call("POST", "/audit-logs", json={"userId": user_id, "action": action, "entity": entity,
                                                       "houseId": house_id, "details": details or {}})

    async def list_audit(self, house_id=None, limit=50):
        res = await self._call("GET", "/audit-logs", params={"size": limit}) or {}
        return res.get("items", [])

    # idempotency is kept by the caller service (the F4 contract has it on houses and reports only)
    async def idem_get(self, scope):
        return self._idem.get(scope)

    async def idem_put(self, scope, response):
        self._idem[scope] = response

    async def ping(self):
        r = await self.http.get(self.base.rsplit("/api/v1", 1)[0] + "/api/v1/health", timeout=self.timeout)
        return r.status_code == 200
