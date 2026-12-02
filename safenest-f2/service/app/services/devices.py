"""DeviceService (F2.1-F2.4, F2.11): register, view, list, update, close."""
from __future__ import annotations

import re

from .. import rules
from ..auth import User
from ..errors import ApiError, bad_request, conflict, forbidden, not_found
from ..mqtt import BrokerDown, device_topics
from ..util import iso

_IMPORT_ID = re.compile(r"^D-[A-Za-z0-9-]{1,30}$")
PUBLIC_FIELDS = ("deviceId", "houseId", "roomId", "type", "model", "serial", "name", "wifiSsid", "status",
                 "lastSeen", "firmware", "targetFirmware", "appliedVersion", "posX", "posY", "version",
                 "createdAt", "closedAt", "closeReason")


def public(device: dict) -> dict:
    return {k: device.get(k) for k in PUBLIC_FIELDS}


class DeviceService:
    def __init__(self, rt):
        self.rt = rt

    async def load(self, user: User, device_id: str, write: bool = False) -> dict:
        d = await self.rt.store.get_device(device_id)
        if not d or not user.can_read(d["houseId"]):
            raise not_found(f"Device {device_id} not found")  # do not reveal other houses' devices
        if write and not user.can_write(d["houseId"]):
            raise forbidden("Only the device team of this house or staff may change devices")
        return d

    # ------------------------------------------------------------ V1 register (Algorithm 7, Table 33)
    async def create(self, user: User, house_id: str, req: dict, idempotency_key: str | None) -> dict:
        scope = f"idem:device:{user.user_id}:{idempotency_key}" if idempotency_key else None
        if scope:
            prior = await self.rt.store.idem_get(scope)
            if prior:
                return prior
        house = await self.rt.store.get_house(house_id)
        allowed = user.can_write(house_id)
        if allowed and not house:
            raise not_found(f"House {house_id} not found")

        field_errs: dict[str, str] = {}
        if req["type"] not in rules.DEVICE_TYPES:
            field_errs["type"] = f"must be one of {list(rules.DEVICE_TYPES)}"
        room = await self.rt.store.get_room(req["roomId"]) if req.get("roomId") else None
        if req["type"] != "gateway" and not req.get("roomId"):
            field_errs["roomId"] = "required for this device type"
        if req["type"] == "camera" and room and room["roomType"] in rules.NO_CAMERA_ROOM_TYPES:
            field_errs["roomId"] = "restrooms have microphones only"
        if req.get("deviceId"):
            if not user.is_staff:
                field_errs["deviceId"] = "only staff may import a device with a fixed id"
            elif not _IMPORT_ID.match(req["deviceId"]):
                field_errs["deviceId"] = "must look like D-2210"
        serial_used = await self.rt.store.device_by_serial(req["serial"]) is not None
        room_in_house = not req.get("roomId") or (room is not None and room["houseId"] == house_id)

        status = rules.decide_registration(allowed, not field_errs, serial_used, room_in_house)
        if status == 403:
            raise forbidden("Only the device team of this house or staff may register devices")
        if status == 400 and field_errs:
            raise bad_request("A field is wrong", fields=field_errs)
        if status == 409:
            raise conflict("Serial already used", serial=req["serial"])
        if status == 400:
            raise bad_request("Room does not belong to this house", fields={"roomId": "not in this house"})

        device_id = req.get("deviceId") or await self.rt.store.next_device_id()
        if req.get("deviceId") and await self.rt.store.get_device(device_id):
            raise conflict("Device id already used", deviceId=device_id)
        wifi = req.get("wifi") or {}
        dev = await self.rt.store.create_device({
            "deviceId": device_id, "houseId": house_id, "roomId": req.get("roomId"), "type": req["type"],
            "model": req.get("model"), "serial": req["serial"], "name": req.get("name") or device_id,
            "wifiSsid": wifi.get("ssid"), "status": "registered", "posX": req.get("posX"), "posY": req.get("posY"),
            "version": 1, "appliedVersion": 0, "createdAt": iso(),
        })
        # A device must never exist in the broker without a record: record first, then credentials;
        # if the broker refuses, remove the record again.
        try:
            username, key = await self.rt.credentials.issue(dev)
        except BrokerDown as e:
            await self.rt.store.delete_device_record(device_id)
            raise ApiError(503, f"MQTT broker unavailable, device not registered: {e}")
        cfg = rules.default_config(dev["type"], room and room["roomType"], self.rt.settings.heartbeat_sec)
        await self.rt.store.save_config({"deviceId": device_id, "version": 1, "params": cfg, "state": "pending",
                                         "changedBy": user.user_id, "diff": {}})
        await self.rt.configs.publish_provision(dev, wifi=wifi or None)
        await self.rt.store.audit(user.user_id, "device.create", device_id, house_id,
                                  {"type": dev["type"], "serial": dev["serial"], "roomId": dev["roomId"]})
        prefix = f"sn/{house_id}" if dev["type"] == "gateway" else device_topics(house_id, device_id)
        out = {
            "deviceId": device_id, "configVersion": 1,
            "mqtt": {"host": self.rt.settings.mqtt_public_host, "port": self.rt.settings.mqtt_public_port,
                     "tls": self.rt.settings.mqtt_tls, "username": username, "key": key,
                     "topicPrefix": device_topics(house_id, device_id), "aclPrefix": prefix},
        }
        if scope:
            await self.rt.store.idem_put(scope, out)
        await self.rt.bus.device_state(dev, {"state": "registered"})
        return out

    # ------------------------------------------------------------ V2, V3
    async def view(self, user: User, device_id: str) -> dict:
        d = await self.load(user, device_id)
        st = await self.rt.state.state_of(d)
        latest = await self.rt.store.latest_config(device_id)
        wanted = latest["version"] if latest else 0
        return {**public(d), "state": st["state"], "signalDbm": st.get("signalDbm"), "battery": st.get("battery"),
                "lastSeen": st.get("lastSeen") or d.get("lastSeen"), "streaming": bool(st.get("streaming")),
                "appliedVersion": d.get("appliedVersion") or 0, "wantedVersion": wanted,
                "applyState": latest["state"] if latest else None,
                "cameraLocked": await self.rt.configs.camera_locked(d)}

    async def list(self, user: User, house_id: str, status: str | None, room_id: str | None, type_: str | None,
                   page: int, size: int) -> dict:
        if not user.can_read(house_id):
            raise forbidden("House not allowed")
        if not await self.rt.store.get_house(house_id):
            raise not_found(f"House {house_id} not found")
        # The filter on status uses the live state, so it is applied after the join.
        items, _ = await self.rt.store.list_devices(house_id, None, room_id, type_, 1, 10_000)
        out = []
        for d in items:
            st = await self.rt.state.state_of(d)
            if status and st["state"] != status:
                continue
            latest = await self.rt.store.latest_config(d["deviceId"])
            out.append({"deviceId": d["deviceId"], "name": d["name"], "type": d["type"], "model": d["model"],
                        "roomId": d["roomId"], "state": st["state"], "signalDbm": st.get("signalDbm"),
                        "battery": st.get("battery"), "lastSeen": st.get("lastSeen") or d.get("lastSeen"),
                        "configVersion": d.get("appliedVersion") or 0,
                        "wantedVersion": latest["version"] if latest else 0,
                        "firmware": d.get("firmware"), "posX": d.get("posX"), "posY": d.get("posY")})
        total = len(out)
        return {"items": out[(page - 1) * size: page * size], "page": page, "size": size, "total": total}

    # ------------------------------------------------------------ V4 update (F2.2, F2.11)
    async def update(self, user: User, device_id: str, body: dict) -> dict:
        d = await self.load(user, device_id, write=True)
        if d["status"] == "closed":
            raise not_found("Device is closed")
        fields = {}
        if body.get("name") is not None:
            fields["name"] = body["name"]
        if body.get("roomId") is not None and body["roomId"] != d["roomId"]:
            room = await self.rt.store.get_room(body["roomId"])
            if not room or room["houseId"] != d["houseId"]:
                raise bad_request("Room does not belong to this house", fields={"roomId": "not in this house"})
            if d["type"] == "camera" and room["roomType"] in rules.NO_CAMERA_ROOM_TYPES:
                raise bad_request("Restrooms have microphones only", fields={"roomId": "no camera here"})
            fields["roomId"] = body["roomId"]
        for k in ("posX", "posY"):
            if body.get(k) is not None:
                fields[k] = body[k]
        new_fw = body.get("targetFirmware")
        if new_fw is not None:
            fields["targetFirmware"] = new_fw
        d2 = await self.rt.store.update_device(device_id, fields, expected_version=body["version"])
        await self.rt.store.audit(user.user_id, "device.update", device_id, d["houseId"], fields)
        if new_fw and new_fw != d2.get("firmware"):
            st = await self.rt.state.state_of(d2)
            if st["state"] in ("online", "degraded"):
                try:  # "tells the device to update when idle"; otherwise sent on reconnect
                    await self.rt.commands.dispatch(d2, "update", {"firmware": new_fw, "when": "idle"},
                                                    user_id=user.user_id)
                except ApiError:
                    pass
        return public(d2)

    # ------------------------------------------------------------ V5 close
    async def close(self, user: User, device_id: str, reason: str) -> None:
        d = await self.load(user, device_id, write=True)
        if d["status"] == "closed":
            return
        if await self.rt.state.is_streaming(d):
            raise ApiError(409, "Stop the stream before deleting the device", code="STREAM_RUNNING")
        st = await self.rt.state.state_of(d)
        if st["state"] in ("online", "degraded"):
            try:  # tell the device to stop before its key stops working
                await self.rt.publisher.publish(f"{device_topics(d['houseId'], device_id)}/cmd",
                                                {"schema": "sn.cmd/1", "commandId": f"close-{device_id}",
                                                 "cmd": "decommission", "args": {"reason": reason}, "ts": iso()})
            except BrokerDown:
                pass
        try:
            await self.rt.credentials.revoke(d)
        except BrokerDown as e:
            raise ApiError(503, f"MQTT broker unavailable, credentials not revoked: {e}")
        d = await self.rt.store.update_device(device_id, {"status": "closed", "closedAt": iso(), "closeReason": reason})
        await self.rt.cache.delete(device_id)
        await self.rt.store.audit(user.user_id, "device.delete", device_id, d["houseId"], {"reason": reason})
        await self.rt.bus.device_state(d, {"state": "closed", "lastSeen": d.get("lastSeen")})

    # ------------------------------------------------------------ V13
    async def rotate(self, user: User, device_id: str) -> dict:
        d = await self.load(user, device_id, write=True)
        if d["status"] == "closed":
            raise not_found("Device is closed")
        try:
            username, key = await self.rt.credentials.rotate(d)
        except BrokerDown as e:
            raise ApiError(503, f"MQTT broker unavailable: {e}")
        await self.rt.store.audit(user.user_id, "device.credentials.rotate", device_id, d["houseId"])
        return {"username": username, "key": key, "note": "shown once; the device must reconnect with the new key"}
