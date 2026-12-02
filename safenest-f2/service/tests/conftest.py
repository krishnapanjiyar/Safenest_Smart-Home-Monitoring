import asyncio
import json
import os
import sys

import httpx
import pytest
import pytest_asyncio

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.auth import mint  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.mqtt import MemoryBrokerAdmin  # noqa: E402
from app.runtime import NullPublisher, Runtime  # noqa: E402
from app.store import SqliteStore  # noqa: E402

SECRET = "test-secret"


def settings(**over) -> Settings:
    s = Settings()
    s.jwt_secret = SECRET
    s.enable_mqtt = False
    s.f3_url = ""
    s.redis_url = ""
    s.ack_timeout_sec = 0.15
    s.wifi_test_timeout_sec = 0.4
    s.offline_after_sec = 1
    s.sweep_sec = 3600  # tests call sweep() themselves
    s.telemetry_save_every = 1
    for k, v in over.items():
        setattr(s, k, v)
    return s


class Env:
    """A running runtime + HTTP client + helpers that act as the device."""

    def __init__(self, rt: Runtime, client: httpx.AsyncClient):
        self.rt = rt
        self.c = client
        self.pub: NullPublisher = rt.publisher  # type: ignore[assignment]
        self.admin: MemoryBrokerAdmin = rt.admin  # type: ignore[assignment]

    @staticmethod
    def h(role="staff", houses=None, sub="u1"):
        return {"Authorization": "Bearer " + mint(SECRET, sub, role, houses or [])}

    @property
    def staff(self):
        return self.h("staff")

    @property
    def dt(self):
        return self.h("device_team", ["H-1042"], "tech1")

    @property
    def owner(self):
        return self.h("owner", ["H-1042"], "maria")

    async def register(self, type_="microphone", room="R-KIT", serial=None, headers=None, **extra):
        body = {"type": type_, "model": "SN-Mic-2", "serial": serial or f"S-{os.urandom(4).hex()}",
                "roomId": room, "wifi": {"ssid": "Lopez-Home", "secret": "pw"}, **extra}
        r = await self.c.post("/api/v1/houses/H-1042/devices", json=body, headers=headers or self.dt)
        return r

    async def msg(self, house, dev, suffix, payload):
        raw = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        await self.rt.on_message(f"sn/{house}/{dev}/{suffix}", raw.encode() if isinstance(raw, str) else raw)

    async def beat(self, dev, house="H-1042", **kw):
        p = {"ts": "now", "signalDbm": -55, "battery": 90, "cpu": 10, "firmware": "1.0.0", **kw}
        await self.msg(house, dev, "telemetry", p)

    def cmds(self, dev):
        return [json.loads(p) if isinstance(p, str) else p for t, p, *_ in self.pub.sent if t.endswith(f"/{dev}/cmd")]

    def last_cmd(self, dev):
        c = self.cmds(dev)
        return c[-1] if c else None

    async def ack(self, dev, cmd=None, ok=True, house="H-1042", **kw):
        cmd = cmd or self.last_cmd(dev)
        body = {"commandId": cmd["commandId"], "ok": ok, **kw}
        if cmd.get("config"):
            body.setdefault("appliedVersion", cmd["config"]["version"])
        await self.msg(house, dev, "ack", body)

    async def online(self, dev, provision=True):
        """First connect: heartbeat + provisioning ack."""
        await self.beat(dev)
        if provision:
            await self.msg("H-1042", dev, "ack", {"commandId": "provision", "ok": True, "appliedVersion": 1})


@pytest_asyncio.fixture
async def env(tmp_path):
    rt = Runtime(settings(db_path=str(tmp_path / "f2.db")), store=SqliteStore(str(tmp_path / "f2.db")),
                 publisher=NullPublisher(), admin=MemoryBrokerAdmin())
    app = create_app(rt)
    app.state.rt = rt
    await rt.start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield Env(rt, c)
    await rt.stop()


async def eventually(fn, timeout=2.0, step=0.02):
    end = asyncio.get_running_loop().time() + timeout
    while True:
        res = await fn()
        if res:
            return res
        if asyncio.get_running_loop().time() > end:
            return res
        await asyncio.sleep(step)
