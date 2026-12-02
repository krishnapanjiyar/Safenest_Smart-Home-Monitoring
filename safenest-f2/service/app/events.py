"""Event routing of the device manager (design Table 11 and section 3.5).

* device.state  -> Redis channel evt:house:{houseId}   (F1 forwards it over WebSocket)
* device.missed -> Redis channel evt:device:missed      (F3 raises a device alert)

The alert monitor as built today has no Redis subscriber; it takes
device.missed at POST /devices/{id}/missed. When F3_URL is set the bus also
calls that endpoint, so the integration works with the current F3 code.

A short in-memory feed of the last events backs the demo console.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
from typing import Any

import httpx

from .util import iso

log = logging.getLogger("f2.events")


class EventBus:
    def __init__(self, redis_client: Any | None, f3_url: str = "", f3_token: str = "", http: httpx.AsyncClient | None = None,
                 f3_fast_forward: bool = False):
        self.f3_fast_forward = f3_fast_forward
        self.r = redis_client
        self.f3_url = f3_url.rstrip("/")
        self.f3_token = f3_token
        self.http = http
        self.recent: collections.deque[dict] = collections.deque(maxlen=200)
        self.stats = {"published": 0, "f3MissedSent": 0, "f3MissedFailed": 0}
        self._tasks: set[asyncio.Task] = set()

    async def _publish(self, channel: str, event: dict) -> None:
        self.recent.appendleft({"channel": channel, "at": iso(), **event})
        self.stats["published"] += 1
        if self.r is not None:
            try:
                await self.r.publish(channel, json.dumps(event))
            except Exception as e:  # never let a Redis hiccup break the MQTT handler
                log.warning("redis publish %s failed: %s", channel, e)

    async def device_state(self, device: dict, state: dict, **extra) -> None:
        ev = {
            "type": "device.state",
            "deviceId": device["deviceId"],
            "houseId": device["houseId"],
            "state": state.get("state"),
            "signalDbm": state.get("signalDbm"),
            "lastSeen": state.get("lastSeen"),
            **{k: v for k, v in extra.items() if v is not None},
        }
        await self._publish(f"evt:house:{device['houseId']}", ev)

    async def device_missed(self, device: dict, event_id: str, last_seen: str | None, offline_since: str) -> None:
        ev = {"type": "device.missed", "eventId": event_id, "houseId": device["houseId"],
              "deviceId": device["deviceId"], "lastSeen": last_seen, "offlineSince": offline_since}
        await self._publish("evt:device:missed", ev)
        if self.f3_url and self.http is not None:
            self._spawn(self._post_missed(device["deviceId"], ev))

    async def note(self, kind: str, **fields) -> None:
        """Feed-only entry (command results, bridge activity) for the console."""
        self.recent.appendleft({"channel": "feed", "at": iso(), "type": kind, **fields})

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _post_missed(self, device_id: str, ev: dict) -> None:
        body = {"eventId": ev["eventId"], "lastSeen": ev["lastSeen"], "offlineSince": ev["offlineSince"]}
        if self.f3_fast_forward:
            body.pop("offlineSince")
        for attempt in range(3):
            try:
                resp = await self.http.post(f"{self.f3_url}/devices/{device_id}/missed", json=body,
                                            headers={"Authorization": f"Bearer {self.f3_token}"}, timeout=5)
                if resp.status_code < 500:
                    if resp.status_code < 300:
                        self.stats["f3MissedSent"] += 1
                    else:
                        self.stats["f3MissedFailed"] += 1
                        log.warning("F3 refused device.missed for %s: %s %s", device_id, resp.status_code, resp.text[:200])
                    return
            except httpx.HTTPError as e:
                log.warning("F3 device.missed attempt %d failed: %s", attempt + 1, e)
            await asyncio.sleep(1 + attempt * 2)
        self.stats["f3MissedFailed"] += 1

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
