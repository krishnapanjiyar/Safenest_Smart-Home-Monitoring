"""Live device state: Redis key dev:state:{deviceId}, expires after 5 minutes.

Falls back to an in-process dict when REDIS_URL is empty (local runs, tests).
"""
from __future__ import annotations

import json
import time
from typing import Any


class StateCache:
    def __init__(self, redis_client: Any | None, ttl_sec: int = 300):
        self.r = redis_client
        self.ttl = ttl_sec
        self._mem: dict[str, tuple[float, dict]] = {}

    @staticmethod
    def key(device_id: str) -> str:
        return f"dev:state:{device_id}"

    async def get(self, device_id: str) -> dict | None:
        if self.r is not None:
            raw = await self.r.get(self.key(device_id))
            return json.loads(raw) if raw else None
        item = self._mem.get(device_id)
        if not item or item[0] < time.monotonic():
            self._mem.pop(device_id, None)
            return None
        return dict(item[1])

    async def set(self, device_id: str, state: dict) -> None:
        if self.r is not None:
            await self.r.set(self.key(device_id), json.dumps(state), ex=self.ttl)
            await self.r.sadd("dev:active", device_id)
            return
        self._mem[device_id] = (time.monotonic() + self.ttl, dict(state))

    async def delete(self, device_id: str) -> None:
        if self.r is not None:
            await self.r.delete(self.key(device_id))
            await self.r.srem("dev:active", device_id)
            return
        self._mem.pop(device_id, None)

    async def active_ids(self) -> list[str]:
        if self.r is not None:
            return list(await self.r.smembers("dev:active"))
        return list(self._mem)

    async def ping(self) -> bool:
        if self.r is None:
            return True
        return bool(await self.r.ping())
