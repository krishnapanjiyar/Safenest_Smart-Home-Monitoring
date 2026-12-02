"""StateTracker (F2.8): heartbeats, last-will status, and the offline sweep.

Device states (Fig. 45, Table 35):
  registered --first connect--> online <--> degraded
  online/degraded --90 s silent or last will--> offline --heartbeat--> online
  any --delete--> closed
"""
from __future__ import annotations

import asyncio
import logging
import time

from .. import rules
from ..util import iso, parse_iso, seconds_since, utcnow

log = logging.getLogger("f2.state")
LIVE = ("online", "degraded")


class StateTracker:
    def __init__(self, rt):
        self.rt = rt
        self.s = rt.settings
        self._beats: dict[str, int] = {}
        self._missed: dict[str, tuple[float, str, str | None, str]] = {}  # deviceId -> (monotonic, eventId, lastSeen, since)
        self._task: asyncio.Task | None = None

    async def state_of(self, device: dict) -> dict:
        """Live state from the cache; falls back to the stored record."""
        if device["status"] == "closed":
            return {"state": "closed", "lastSeen": device.get("lastSeen")}
        st = await self.rt.cache.get(device["deviceId"])
        if st:
            return st
        status = device["status"]
        if status in LIVE:
            # No cached heartbeat (restart, or cache expired): judge by lastSeen.
            silent = seconds_since(device.get("lastSeen"))
            status = rules.decide_state(False, silent, None, None, self.s.offline_after_sec)
        return {"state": status, "lastSeen": device.get("lastSeen")}

    async def on_telemetry(self, house_id: str, device_id: str, msg: dict) -> None:
        device = await self.rt.store.get_device(device_id)
        if not device or device["houseId"] != house_id or device["status"] == "closed":
            return
        prev = await self.rt.cache.get(device_id)
        prev_state = prev["state"] if prev else device["status"]
        signal, battery = msg.get("signalDbm"), msg.get("battery")
        new_state = rules.decide_state(False, 0, signal, battery, self.s.offline_after_sec,
                                       self.s.degraded_signal_dbm, self.s.degraded_battery_pct)
        now = iso()
        st = {
            "state": new_state, "lastSeen": now, "signalDbm": signal, "battery": battery, "cpu": msg.get("cpu"),
            "firmware": msg.get("firmware"), "configVersion": msg.get("configVersion"),
            "streaming": msg.get("streaming", prev.get("streaming") if prev else False),
        }
        for k in ("outboxSize", "lastSync", "linkQuality", "linkState"):  # gateway extras (V14)
            if k in msg:
                st[k] = msg[k]
        await self.rt.cache.set(device_id, st)

        n = self._beats.get(device_id, 0) + 1
        self._beats[device_id] = n
        changed = new_state != prev_state
        if changed or n % self.s.telemetry_save_every == 1 or self.s.telemetry_save_every <= 1:
            fields = {"status": new_state, "lastSeen": now}
            if msg.get("firmware"):
                fields["firmware"] = msg["firmware"]
            device = await self.rt.store.update_device(device_id, fields)
            await self.rt.store.save_telemetry({"houseId": house_id, "deviceId": device_id, "ts": now,
                                                "state": new_state, "signalDbm": signal, "cpu": msg.get("cpu"),
                                                "battery": battery, "firmware": msg.get("firmware"),
                                                "configVersion": msg.get("configVersion")})
        if changed:
            await self.rt.bus.device_state(device, st, appliedVersion=device.get("appliedVersion"))
            if prev_state not in LIVE:
                self._missed.pop(device_id, None)
                await self._on_reconnect(device, first=prev_state == "registered")

    async def _on_reconnect(self, device: dict, first: bool) -> None:
        log.info("device %s is back (first connect=%s)", device["deviceId"], first)
        await self.rt.configs.deliver_pending(device)
        tgt = device.get("targetFirmware")
        if tgt and tgt != device.get("firmware"):
            try:
                await self.rt.commands.dispatch(device, "update", {"firmware": tgt, "when": "idle"})
            except Exception as e:  # another command running etc.; next reconnect tries again
                log.info("firmware update for %s not sent: %s", device["deviceId"], e)

    async def on_status(self, house_id: str, device_id: str, payload: str) -> None:
        """Last-will message from the broker: 'offline' (or {'state': 'offline'})."""
        device = await self.rt.store.get_device(device_id)
        if not device or device["houseId"] != house_id or device["status"] == "closed":
            return
        state = payload.strip().strip('"').lower()
        if state.startswith("{"):
            import json
            state = str(json.loads(payload).get("state", "")).lower()
        if state == "offline":
            await self.go_offline(device, reason="last will")

    async def go_offline(self, device: dict, reason: str) -> None:
        st = await self.rt.cache.get(device["deviceId"]) or {}
        if device["status"] == "offline" and st.get("state") in (None, "offline"):
            return
        last_seen = st.get("lastSeen") or device.get("lastSeen")
        now = iso()
        st = {**st, "state": "offline", "lastSeen": last_seen, "streaming": False}
        await self.rt.cache.set(device["deviceId"], st)
        device = await self.rt.store.update_device(device["deviceId"], {"status": "offline"})
        await self.rt.store.save_telemetry({"houseId": device["houseId"], "deviceId": device["deviceId"], "ts": now,
                                            "state": "offline"})
        await self.rt.bus.device_state(device, st)
        epoch = int((parse_iso(last_seen) or utcnow()).timestamp())
        event_id = f"missed-{device['deviceId']}-{epoch}"
        self._missed[device["deviceId"]] = (time.monotonic(), event_id, last_seen, now)
        await self.rt.bus.device_missed(device, event_id, last_seen, now)
        log.info("device %s offline (%s)", device["deviceId"], reason)

    async def set_streaming(self, device: dict, on: bool) -> None:
        st = await self.rt.cache.get(device["deviceId"]) or {"state": device["status"], "lastSeen": device.get("lastSeen")}
        st["streaming"] = on
        await self.rt.cache.set(device["deviceId"], st)

    async def is_streaming(self, device: dict) -> bool:
        st = await self.rt.cache.get(device["deviceId"])
        return bool(st and st.get("streaming"))

    # ------------------------------------------------------------ sweep (Algorithm 9)
    async def sweep(self) -> int:
        n = 0
        for d in await self.rt.store.live_devices():
            st = await self.rt.cache.get(d["deviceId"])
            last = (st or {}).get("lastSeen") or d.get("lastSeen")
            silent = seconds_since(last)
            if rules.decide_state(False, silent, None, None, self.s.offline_after_sec) == "offline":
                await self.go_offline(d, reason=f"silent {silent and int(silent)} s")
                n += 1
        await self._repeat_missed()
        return n

    async def _repeat_missed(self) -> None:
        """device.missed again for devices that are still offline (same episode, same eventId)."""
        for device_id, (at, event_id, last_seen, since) in list(self._missed.items()):
            if time.monotonic() - at < self.s.missed_repeat_sec:
                continue
            d = await self.rt.store.get_device(device_id)
            if not d or d["status"] != "offline":
                self._missed.pop(device_id, None)
                continue
            self._missed[device_id] = (time.monotonic(), event_id, last_seen, since)
            await self.rt.bus.device_missed(d, event_id, last_seen, since)

    async def run_sweeper(self) -> None:
        while True:
            await asyncio.sleep(self.s.sweep_sec)
            try:
                await self.sweep()
            except Exception:
                log.exception("sweep failed")
