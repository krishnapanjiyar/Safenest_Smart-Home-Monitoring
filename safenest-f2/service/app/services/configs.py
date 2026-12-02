"""ConfigService (F2.5): numbered configuration versions, applied only on /ack.

Version states: pending -> sent -> applied | failed; an older version that was
never applied when a newer one lands becomes superseded.
Rule 1 of the behaviour analysis: a configuration counts as applied only when
the device says so, never when the cloud sends it.
"""
from __future__ import annotations

from .. import rules
from ..errors import ApiError, bad_request, conflict, forbidden, not_found
from ..mqtt import BrokerDown, device_topics
from ..util import iso


class ConfigService:
    def __init__(self, rt):
        self.rt = rt

    async def _room(self, device: dict) -> dict | None:
        return await self.rt.store.get_room(device["roomId"]) if device.get("roomId") else None

    async def camera_locked(self, device: dict, params: dict | None = None) -> bool:
        """startStream lock for a camera: locked room, or camera switched off in the config."""
        if device["type"] != "camera":
            return False
        room = await self._room(device)
        if rules.camera_locked(room and room["roomType"], bool(room and room["cameraAllowed"])):
            return True
        if params is None:
            latest = await self.rt.store.latest_config(device["deviceId"])
            params = latest["params"] if latest else {}
        return params.get("camera") == "off"

    async def propose(self, user_id: str, device: dict, params: dict, expected_version: int) -> dict:
        """Algorithm 8 and decision table 34."""
        if device["status"] == "closed":
            raise not_found("Device is closed")
        old = await self.rt.store.latest_config(device["deviceId"])
        current = old["version"] if old else 0
        merged = {**(old["params"] if old else {}), **params}
        errs = rules.ConfigRules.validate(merged, device["type"])
        room = await self._room(device)
        room_ok = not (merged.get("camera") == "on" and
                       rules.camera_locked(room and room["roomType"], bool(room and room["cameraAllowed"])))
        st = await self.rt.state.state_of(device)
        online = st["state"] in ("online", "degraded")
        decision = rules.decide_config(not errs, expected_version == current, room_ok, online)
        if decision == "400":
            raise bad_request("Configuration values are not valid", fields=errs)
        if decision == "409":
            raise conflict("Old version: reload the configuration and repeat the change",
                           currentVersion=current)
        if decision == "403":
            raise forbidden("Camera is not allowed in this room (room camera lock)")
        new_version = current + 1
        cfg = await self.rt.store.save_config({
            "deviceId": device["deviceId"], "version": new_version, "params": merged, "state": "pending",
            "changedBy": user_id, "diff": rules.ConfigRules.diff(old["params"] if old else {}, merged),
        })
        await self.rt.store.audit(user_id, "device.config", device["deviceId"], device["houseId"],
                                  {"version": new_version, "diff": cfg["diff"]})
        apply_state = "pending"
        if decision == "send":
            apply_state = await self._send(device, new_version, user_id)
        await self.rt.bus.device_state(device, st, appliedVersion=device.get("appliedVersion"),
                                       wantedVersion=new_version, applyState=apply_state)
        return {"version": new_version, "applyState": apply_state}

    async def _send(self, device: dict, version: int, user_id: str = "system") -> str:
        try:
            await self.rt.commands.dispatch(device, "applyConfig", {}, user_id=user_id, config_version=version,
                                            check_running=False)
        except ApiError:
            return "pending"  # went offline in between: delivered on reconnect
        await self.rt.store.set_config_state(device["deviceId"], version, "sent")
        return "sent"

    async def rollback(self, user_id: str, device: dict, to_version: int) -> dict:
        """Rolling back creates a new version that copies the old values (history is never rewritten)."""
        target = await self.rt.store.get_config(device["deviceId"], to_version)
        if not target:
            raise not_found(f"No configuration version {to_version}")
        latest = await self.rt.store.latest_config(device["deviceId"])
        res = await self.propose(user_id, device, target["params"], latest["version"])
        res["rolledBackFrom"] = to_version
        return res

    async def mark_applied(self, device: dict, version: int) -> None:
        cfg = await self.rt.store.get_config(device["deviceId"], version)
        if not cfg:
            return
        await self.rt.store.set_config_state(device["deviceId"], version, "applied", iso())
        for older in await self.rt.store.list_configs(device["deviceId"]):
            if older["version"] < version and older["state"] in ("pending", "sent"):
                await self.rt.store.set_config_state(device["deviceId"], older["version"], "superseded")
        if version > (device.get("appliedVersion") or 0):
            device = await self.rt.store.update_device(device["deviceId"], {"appliedVersion": version})
        latest = await self.rt.store.latest_config(device["deviceId"])
        st = await self.rt.state.state_of(device)
        await self.rt.bus.device_state(device, st, appliedVersion=version, wantedVersion=latest["version"],
                                       applyState="applied" if latest["version"] == version else "pending")

    async def on_delivery_failed(self, device_id: str, version: int) -> None:
        cfg = await self.rt.store.get_config(device_id, version)
        if cfg and cfg["state"] in ("pending", "sent"):
            device = await self.rt.store.get_device(device_id)
            st = await self.rt.state.state_of(device)
            # Offline: keep it pending for the next reconnect. Online but no ack: failed.
            new = "pending" if st["state"] == "offline" else "failed"
            await self.rt.store.set_config_state(device_id, version, new)

    async def deliver_pending(self, device: dict) -> None:
        """Called when a device comes back: send the wanted version if it is not applied yet."""
        latest = await self.rt.store.latest_config(device["deviceId"])
        if not latest or latest["version"] <= (device.get("appliedVersion") or 0):
            return
        if latest["version"] == 1:
            await self.publish_provision(device)  # never acked the first config: provision again
            return
        if latest["state"] in ("pending", "failed"):
            await self._send(device, latest["version"])

    # ------------------------------------------------------------ provisioning
    async def publish_provision(self, device: dict, wifi: dict | None = None) -> None:
        """First config, sent once when the device first connects (retained until acked)."""
        cfg = await self.rt.store.get_config(device["deviceId"], 1)
        if not cfg:
            return
        payload = {"schema": "sn.provision/1", "deviceId": device["deviceId"], "houseId": device["houseId"],
                   "config": {"version": 1, "params": cfg["params"]}, "heartbeatSec": self.rt.settings.heartbeat_sec,
                   "ts": iso()}
        if wifi:
            payload["wifi"] = wifi
        try:
            await self.rt.publisher.publish(f"{device_topics(device['houseId'], device['deviceId'])}/provision",
                                            payload, qos=1, retain=True)
        except BrokerDown:
            pass  # stays pending; sent again by deliver_pending on first heartbeat

    async def on_provision_ack(self, device_id: str, msg: dict) -> None:
        device = await self.rt.store.get_device(device_id)
        if not device or not msg.get("ok"):
            return
        try:  # clear the retained message (it may hold the Wi-Fi secret)
            await self.rt.publisher.publish(f"{device_topics(device['houseId'], device_id)}/provision", b"",
                                            qos=1, retain=True)
        except BrokerDown:
            pass
        await self.mark_applied(device, int(msg.get("appliedVersion") or 1))
