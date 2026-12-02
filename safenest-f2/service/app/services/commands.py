"""CommandService (F2.6): send a command, wait 30 s for /ack, retry, give up.

State of a command (Fig. 46): sent -> acked | (retrying -> sent)* -> timeout | failed.
* A command is sent at most MAX_ATTEMPTS times (3).
* A failed ack counts as an attempt.
* A command expires 10 minutes after it was created. The payload carries
  expiresAt, and a device must never execute it later.
* Timers read the record from the store before acting, so an ack handled by
  another service instance (shared subscription) stops the retry here too.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from .. import rules
from ..errors import ApiError, device_offline, forbidden
from ..mqtt import BrokerDown, device_topics
from ..store import INFLIGHT
from ..util import iso, new_id, parse_iso, utcnow

log = logging.getLogger("f2.commands")

SCHEMA = "sn.cmd/1"


class CommandService:
    def __init__(self, rt):
        self.rt = rt
        self.s = rt.settings
        self._timers: dict[str, asyncio.Task] = {}
        self._waiters: dict[str, asyncio.Future] = {}

    # ------------------------------------------------------------ dispatch
    async def dispatch(self, device: dict, cmd: str, args: dict | None = None, *, user_id: str = "system",
                       config_version: int | None = None, check_running: bool = True,
                       camera_locked: bool = False) -> dict:
        state = await self.rt.state.state_of(device)
        online = state["state"] in ("online", "degraded")
        running = None
        if check_running:
            running = await self.rt.store.running_command(device["deviceId"], iso())
        status = rules.decide_command(True, online, cmd == "startStream" and camera_locked, running is not None)
        if status == 409 and not online:
            raise device_offline(device["deviceId"])
        if status == 403:
            raise forbidden("Camera is locked for this room or switched off in the configuration")
        if status == 409:
            raise ApiError(409, f"Command {running['commandId']} ({running['cmd']}) is still running",
                           code="COMMAND_RUNNING", details={"commandId": running["commandId"]})
        now = utcnow()
        c = await self.rt.store.save_command({
            "commandId": new_id("C"), "houseId": device["houseId"], "deviceId": device["deviceId"],
            "cmd": cmd, "args": args or {}, "status": "sent", "attempts": 0, "sentAt": None,
            "expiresAt": iso(now + timedelta(seconds=self.s.command_expiry_sec)), "createdBy": user_id,
            "configVersion": config_version, "createdAt": iso(now),
        })
        await self._send(c)
        return await self.rt.store.get_command(c["commandId"])

    async def _send(self, c: dict) -> None:
        payload = {"schema": SCHEMA, "commandId": c["commandId"], "cmd": c["cmd"], "args": c["args"] or {},
                   "expiresAt": c["expiresAt"], "ts": iso()}
        if c["cmd"] == "applyConfig":
            cfg = await self.rt.store.get_config(c["deviceId"], c["configVersion"])
            payload["config"] = {"version": cfg["version"], "params": cfg["params"]}
        attempts = (c["attempts"] or 0) + 1
        try:
            await self.rt.publisher.publish(f"{device_topics(c['houseId'], c['deviceId'])}/cmd", payload, qos=1)
        except BrokerDown:
            # Counts as an attempt; the timer will retry or give up.
            log.warning("publish of %s failed: broker down", c["commandId"])
        await self.rt.store.update_command(c["commandId"], {"status": "sent", "attempts": attempts, "sentAt": iso()})
        self._arm(c["commandId"])

    def _arm(self, command_id: str) -> None:
        old = self._timers.pop(command_id, None)
        if old and not old.done() and old is not asyncio.current_task():
            old.cancel()
        t = asyncio.create_task(self._watch(command_id))
        self._timers[command_id] = t
        t.add_done_callback(lambda _t, cid=command_id: self._timers.pop(cid, None) if self._timers.get(cid) is _t else None)

    async def _watch(self, command_id: str) -> None:
        await asyncio.sleep(self.s.ack_timeout_sec)
        c = await self.rt.store.get_command(command_id)
        if not c or c["status"] not in INFLIGHT:
            return
        if parse_iso(c["expiresAt"]) <= utcnow():
            await self._finish(c, "timeout", {"error": "expired"})
            return
        if c["attempts"] >= self.s.max_attempts:
            await self._finish(c, "timeout", {"error": f"no ack after {c['attempts']} attempts"})
            return
        device = await self.rt.store.get_device(c["deviceId"])
        st = await self.rt.state.state_of(device)
        if st["state"] not in ("online", "degraded"):
            await self._finish(c, "timeout", {"error": "device went offline"})
            return
        await self.rt.store.update_command(command_id, {"status": "retrying"})
        await self.rt.bus.note("command.retry", commandId=command_id, deviceId=c["deviceId"], attempt=c["attempts"] + 1)
        await self._send(await self.rt.store.get_command(command_id))

    async def _finish(self, c: dict, status: str, result: dict | None = None) -> None:
        await self.rt.store.update_command(c["commandId"], {"status": status, "result": result or {}})
        await self.rt.bus.note("command." + status, commandId=c["commandId"], deviceId=c["deviceId"], cmd=c["cmd"],
                               result=result)
        if c["cmd"] == "applyConfig" and c["configVersion"]:
            await self.rt.configs.on_delivery_failed(c["deviceId"], c["configVersion"])
        if c["cmd"] == "update":
            pass  # the target stays set; it is sent again on the next reconnect
        fut = self._waiters.pop(c["commandId"], None)
        if fut and not fut.done():
            fut.set_result({"ok": False, "status": status, **(result or {})})
        if c["cmd"] == "update" and status == "failed":
            await self.rt.store.audit("system", "device.firmware.failed", c["deviceId"], c["houseId"], result)

    # ------------------------------------------------------------ ack
    async def on_ack(self, house_id: str, device_id: str, msg: dict) -> None:
        command_id = msg.get("commandId")
        if command_id == "provision":
            await self.rt.configs.on_provision_ack(device_id, msg)
            return
        c = await self.rt.store.get_command(command_id) if command_id else None
        if not c or c["deviceId"] != device_id or c["houseId"] != house_id:
            log.info("ack for unknown or foreign command %s from %s", command_id, device_id)
            return
        if c["status"] not in INFLIGHT:
            return  # duplicate ack: the first one already decided
        if msg.get("ok"):
            result = {k: v for k, v in msg.items() if k not in ("commandId", "ok", "schema")}
            await self.rt.store.update_command(command_id, {"status": "acked", "ackAt": iso(), "result": result})
            t = self._timers.pop(command_id, None)
            if t:
                t.cancel()
            await self._on_success(c, msg)
            fut = self._waiters.pop(command_id, None)
            if fut and not fut.done():
                fut.set_result({"ok": True, **result})
            await self.rt.bus.note("command.acked", commandId=command_id, deviceId=device_id, cmd=c["cmd"])
            return
        # failed ack: counts as an attempt
        err = {"error": msg.get("error") or "device reported failure"}
        if c["attempts"] >= self.s.max_attempts or c["cmd"] == "wifiTest":
            t = self._timers.pop(command_id, None)
            if t:
                t.cancel()
            await self._finish(c, "failed", err)
        else:
            await self.rt.store.update_command(command_id, {"status": "retrying", "result": err})
            await self._send(await self.rt.store.get_command(command_id))

    async def _on_success(self, c: dict, msg: dict) -> None:
        device = await self.rt.store.get_device(c["deviceId"])
        if c["cmd"] == "applyConfig":
            await self.rt.configs.mark_applied(device, int(msg.get("appliedVersion") or c["configVersion"]))
        elif c["cmd"] in ("startStream", "stopStream"):
            await self.rt.state.set_streaming(device, c["cmd"] == "startStream")
        elif c["cmd"] == "update":
            fw = msg.get("firmware") or (c["args"] or {}).get("firmware")
            if fw:
                await self.rt.store.update_device(device["deviceId"], {"firmware": fw})
        elif c["cmd"] == "wifiTest":
            ssid = (c["args"] or {}).get("ssid")
            if ssid:
                await self.rt.store.update_device(device["deviceId"], {"wifiSsid": ssid})

    # ------------------------------------------------------------ wifi test (F2.7, V11)
    async def wifi_test(self, device: dict, ssid: str | None, secret: str | None, user_id: str) -> dict:
        args = {"ssid": ssid, "secret": secret} if ssid else {}
        c = await self.dispatch(device, "wifiTest", args, user_id=user_id, check_running=False)
        fut = asyncio.get_running_loop().create_future()
        self._waiters[c["commandId"]] = fut
        if c["status"] == "acked":  # answered before we started waiting
            self._waiters.pop(c["commandId"], None)
            return {"ok": True, **(c["result"] or {})}
        try:
            res = await asyncio.wait_for(asyncio.shield(fut), self.s.wifi_test_timeout_sec)
        except asyncio.TimeoutError:
            self._waiters.pop(c["commandId"], None)
            raise ApiError(408, "The device did not answer the connectivity test", code="TIMEOUT",
                           details={"commandId": c["commandId"]})
        return res

    # ------------------------------------------------------------ restart recovery
    async def recover(self) -> None:
        """After a restart: re-arm timers of in-flight commands; expire old ones."""
        for c in await self.rt.store.inflight_commands():
            if parse_iso(c["expiresAt"]) <= utcnow():
                await self._finish(c, "timeout", {"error": "expired during restart"})
            else:
                self._arm(c["commandId"])

    async def shutdown(self) -> None:
        for t in list(self._timers.values()):
            t.cancel()
