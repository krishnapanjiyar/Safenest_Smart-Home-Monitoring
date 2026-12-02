"""Web service APIs of the device manager (component design, Table 28).

All paths are under /api/v1. V15 (/health) is outside the prefix too, for
the load balancer.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field

from .auth import User, current_user
from .errors import ApiError, bad_request, forbidden, not_found
from .rules import USER_COMMANDS

router = APIRouter(prefix="/api/v1")


def rt(request: Request):
    return request.app.state.rt


# ---------------------------------------------------------------- bodies
class Wifi(BaseModel):
    ssid: str = Field(min_length=1, max_length=64)
    secret: str = Field(default="", max_length=128)


class RegisterBody(BaseModel):
    type: Literal["microphone", "camera", "sensor", "gateway"]
    model: str = Field(min_length=1, max_length=64)
    serial: str = Field(min_length=3, max_length=64)
    roomId: str | None = None
    name: str | None = Field(default=None, max_length=80)
    wifi: Wifi | None = None
    posX: int | None = None
    posY: int | None = None
    deviceId: str | None = Field(default=None, description="staff only: import a pre-provisioned unit")


class UpdateBody(BaseModel):
    version: int
    name: str | None = Field(default=None, max_length=80)
    roomId: str | None = None
    targetFirmware: str | None = Field(default=None, max_length=32)
    posX: int | None = None
    posY: int | None = None


class ConfigBody(BaseModel):
    model_config = {"extra": "allow"}
    version: int = Field(description="the configuration version the caller last saw")


class RollbackBody(BaseModel):
    toVersion: int


class CommandBody(BaseModel):
    cmd: str
    args: dict | None = None


class WifiTestBody(BaseModel):
    ssid: str | None = Field(default=None, max_length=64)
    secret: str | None = Field(default=None, max_length=128)


# ---------------------------------------------------------------- devices
@router.post("/houses/{house_id}/devices", status_code=201, tags=["devices"], summary="V1 register a device")
async def register(house_id: str, body: RegisterBody, request: Request, user: User = Depends(current_user),
                   idempotency_key: str | None = Header(default=None)):
    return await rt(request).devices.create(user, house_id, body.model_dump(exclude_none=True), idempotency_key)


@router.get("/houses/{house_id}/devices", tags=["devices"], summary="V2 list devices and state")
async def list_devices(house_id: str, request: Request, user: User = Depends(current_user),
                       status: str | None = None, roomId: str | None = None, type: str | None = None,
                       page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200)):
    return await rt(request).devices.list(user, house_id, status, roomId, type, page, size)


@router.get("/devices/{device_id}", tags=["devices"], summary="V3 device record and state")
async def get_device(device_id: str, request: Request, user: User = Depends(current_user)):
    return await rt(request).devices.view(user, device_id)


@router.put("/devices/{device_id}", tags=["devices"], summary="V4 update a device")
async def update_device(device_id: str, body: UpdateBody, request: Request, user: User = Depends(current_user)):
    return await rt(request).devices.update(user, device_id, body.model_dump())


@router.delete("/devices/{device_id}", status_code=204, tags=["devices"], summary="V5 delete (close) a device")
async def delete_device(device_id: str, request: Request, user: User = Depends(current_user),
                        reason: str = Query(..., min_length=3)):
    await rt(request).devices.close(user, device_id, reason)
    return Response(status_code=204)


# ---------------------------------------------------------------- configuration
@router.get("/devices/{device_id}/config", tags=["config"], summary="V6 current config or history")
async def get_config(device_id: str, request: Request, user: User = Depends(current_user), history: bool = False):
    r = rt(request)
    d = await r.devices.load(user, device_id)
    if not (user.can_write(d["houseId"]) or user.is_staff or user.role == "service"):
        raise forbidden("Owners see device state, not configuration")
    if history:
        return {"deviceId": device_id, "appliedVersion": d.get("appliedVersion") or 0,
                "items": await r.store.list_configs(device_id)}
    latest = await r.store.latest_config(device_id)
    if not latest:
        raise not_found("No configuration")
    applied = await r.store.get_config(device_id, d.get("appliedVersion") or 0)
    return {"deviceId": device_id, "wanted": latest, "applied": applied,
            "applyState": latest["state"], "cameraLocked": await r.configs.camera_locked(d)}


@router.put("/devices/{device_id}/config", status_code=202, tags=["config"], summary="V7 change configuration")
async def put_config(device_id: str, body: ConfigBody, request: Request, user: User = Depends(current_user)):
    r = rt(request)
    d = await r.devices.load(user, device_id)
    if not user.can_configure(d["houseId"]):
        raise forbidden("Not allowed to configure devices of this house")
    params = {k: v for k, v in body.model_dump().items() if k != "version"}
    if not params:
        raise bad_request("No parameters to change")
    return await r.configs.propose(user.user_id, d, params, body.version)


@router.post("/devices/{device_id}/config/rollback", status_code=202, tags=["config"], summary="V8 roll back")
async def rollback(device_id: str, body: RollbackBody, request: Request, user: User = Depends(current_user)):
    r = rt(request)
    d = await r.devices.load(user, device_id, write=True)
    return await r.configs.rollback(user.user_id, d, body.toVersion)


# ---------------------------------------------------------------- commands
@router.post("/devices/{device_id}/commands", status_code=202, tags=["commands"], summary="V9 send a command")
async def send_command(device_id: str, body: CommandBody, request: Request, user: User = Depends(current_user)):
    r = rt(request)
    d = await r.devices.load(user, device_id, write=True)
    if body.cmd not in USER_COMMANDS:
        raise bad_request(f"cmd must be one of {list(USER_COMMANDS)}", fields={"cmd": "unknown command"})
    if d["status"] == "closed":
        raise not_found("Device is closed")
    if body.cmd == "applyConfig":
        latest = await r.store.latest_config(device_id)
        res = await r.configs._send(d, latest["version"], user.user_id) if latest else "pending"
        if res != "sent":
            raise ApiError(409, f"Device {device_id} is offline", code="DEVICE_OFFLINE")
        cmds = await r.store.list_commands(device_id, 1)
        return {"commandId": cmds[0]["commandId"], "status": "sent"}
    args = dict(body.args or {})
    if body.cmd == "update":
        args.setdefault("firmware", d.get("targetFirmware"))
        if not args["firmware"]:
            raise bad_request("Set targetFirmware (V4) or pass args.firmware", fields={"args.firmware": "missing"})
    c = await r.commands.dispatch(d, body.cmd, args, user_id=user.user_id,
                                  camera_locked=await r.configs.camera_locked(d))
    await r.store.audit(user.user_id, f"device.command.{body.cmd}", device_id, d["houseId"], {"commandId": c["commandId"]})
    return {"commandId": c["commandId"], "status": c["status"]}


@router.get("/commands/{command_id}", tags=["commands"], summary="V10 command status")
async def get_command(command_id: str, request: Request, user: User = Depends(current_user)):
    r = rt(request)
    c = await r.store.get_command(command_id)
    if not c or not user.can_read(c["houseId"]) or user.role == "owner":
        raise not_found("Command not found")
    return c


@router.get("/devices/{device_id}/commands", tags=["commands"], summary="Command log of a device")
async def list_commands(device_id: str, request: Request, user: User = Depends(current_user),
                        limit: int = Query(20, ge=1, le=200)):
    r = rt(request)
    await r.devices.load(user, device_id)
    return {"items": await r.store.list_commands(device_id, limit)}


@router.post("/devices/{device_id}/wifi-test", tags=["commands"], summary="V11 connectivity test")
async def wifi_test(device_id: str, request: Request, user: User = Depends(current_user),
                    body: WifiTestBody | None = None):
    r = rt(request)
    d = await r.devices.load(user, device_id, write=True)
    body = body or WifiTestBody()
    res = await r.commands.wifi_test(d, body.ssid, body.secret, user.user_id)
    await r.store.audit(user.user_id, "device.wifi-test", device_id, d["houseId"], {"ok": res.get("ok"), "ssid": body.ssid})
    return {"ok": bool(res.get("ok")), "signalDbm": res.get("signalDbm"), "latencyMs": res.get("latencyMs"),
            "message": res.get("message") or res.get("error") or ("connected" if res.get("ok") else "failed")}


# ---------------------------------------------------------------- state, credentials, gateway
@router.get("/devices/{device_id}/state", tags=["state"], summary="V12 state history")
async def state_history(device_id: str, request: Request, user: User = Depends(current_user),
                        from_: str | None = Query(None, alias="from"), to: str | None = None,
                        step: int | None = Query(None, ge=1, description="bucket size in seconds")):
    r = rt(request)
    d = await r.devices.load(user, device_id)
    series = await r.store.telemetry_series(device_id, from_, to)
    if step and series:
        from .util import parse_iso
        buckets: dict[int, dict] = {}
        for p in series:
            b = int(parse_iso(p["ts"]).timestamp()) // step
            buckets[b] = p  # last point of each bucket
        series = list(buckets.values())
    now = await r.state.state_of(d)
    return {"deviceId": device_id, "current": now, "series": series}


@router.post("/devices/{device_id}/credentials/rotate", tags=["devices"], summary="V13 rotate the device key")
async def rotate(device_id: str, request: Request, user: User = Depends(current_user)):
    return await rt(request).devices.rotate(user, device_id)


@router.get("/houses/{house_id}/gateway", tags=["state"], summary="V14 edge gateway state")
async def gateway(house_id: str, request: Request, user: User = Depends(current_user)):
    r = rt(request)
    if not user.can_read(house_id) or user.role == "owner":
        raise forbidden("House not allowed")
    items, _ = await r.store.list_devices(house_id, None, None, "gateway", 1, 10)
    if not items:
        raise not_found("No gateway registered for this house")
    g = items[0]
    st = await r.state.state_of(g)
    return {"deviceId": g["deviceId"], "state": st["state"], "lastSeen": st.get("lastSeen"),
            "linkQuality": st.get("linkQuality") or st.get("signalDbm"), "linkState": st.get("linkState"),
            "bufferedItems": st.get("outboxSize", 0), "lastSync": st.get("lastSync")}


# ---------------------------------------------------------------- helpers for the console (not in Table 28)
@router.get("/houses/{house_id}/rooms", tags=["console"], summary="Rooms of a house (P4 read-through)")
async def rooms(house_id: str, request: Request, user: User = Depends(current_user)):
    if not user.can_read(house_id):
        raise forbidden("House not allowed")
    return {"items": await rt(request).store.list_rooms(house_id)}


@router.get("/houses", tags=["console"], summary="Houses visible to the caller")
async def houses(request: Request, user: User = Depends(current_user)):
    r = rt(request)
    if hasattr(r.store, "list_houses"):
        allh = await r.store.list_houses()
    else:
        allh = [{"houseId": h} for h in user.houses]
    return {"items": [h for h in allh if user.can_read(h["houseId"])]}


@router.get("/device-events", tags=["console"], summary="Recent device.state, device.missed and command events")
async def device_events(request: Request, user: User = Depends(current_user), houseId: str | None = None,
                        limit: int = Query(50, ge=1, le=200)):
    out = []
    for e in rt(request).bus.recent:
        h = e.get("houseId")
        if h and not user.can_read(h):
            continue
        if houseId and h and h != houseId:
            continue
        out.append(e)
        if len(out) >= limit:
            break
    return {"items": out}


@router.get("/audit-logs", tags=["console"], summary="Audit entries written by the device manager")
async def audit(request: Request, user: User = Depends(current_user), houseId: str | None = None):
    if not user.is_staff:
        raise forbidden("Staff only")
    return {"items": await rt(request).store.list_audit(houseId)}


@router.get("/demo/tokens", tags=["console"], summary="Demo tokens (only when DEMO_TOKENS=true)")
async def demo_tokens(request: Request):
    s = rt(request).settings
    if not s.demo_tokens:
        raise not_found("Demo tokens are disabled")
    from .auth import mint
    day = 24 * 3600
    return {"staff": mint(s.jwt_secret, "staff-1", "staff", [], day),
            "device_team": mint(s.jwt_secret, "tech-1", "device_team", ["H-1042"], day),
            "owner": mint(s.jwt_secret, "owner-maria", "owner", ["H-1042"], day)}


health_router = APIRouter()


@health_router.get("/health", tags=["health"], summary="V15 health for the load balancer")
@health_router.get("/api/v1/health", include_in_schema=False)
async def health(request: Request, response: Response):
    h = await rt(request).health()
    if h["status"] != "ok":
        response.status_code = 503
    return h
