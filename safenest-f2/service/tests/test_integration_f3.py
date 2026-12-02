"""Integration with the alert monitor (F3): event bridge and device.missed, against a mock F3."""
import asyncio
import json

import httpx

from app.events import EventBus
from app.services.bridge import to_f3
from conftest import eventually


class FakeF3:
    def __init__(self, known=("D-210",)):
        self.known = set(known)
        self.events, self.missed, self.seen = [], [], set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer staff-token"
        body = json.loads(request.content)
        if request.url.path == "/events":
            if body["deviceId"] not in self.known:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "Unknown device"}})
            dup = body["eventId"] in self.seen
            self.seen.add(body["eventId"])
            self.events.append(body)
            return httpx.Response(200, json={"eventId": body["eventId"], "duplicate": dup, "alertId": "A-1"})
        if request.url.path.endswith("/missed"):
            self.missed.append((request.url.path, body))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)


def wire(env, f3: FakeF3):
    http = httpx.AsyncClient(transport=httpx.MockTransport(f3.handler))
    env.rt.settings.f3_url = "http://f3"
    env.rt.settings.f3_token = "staff-token"
    env.rt.bridge.http = http
    env.rt.bus.http, env.rt.bus.f3_url, env.rt.bus.f3_token = http, "http://f3", "staff-token"
    return http


async def test_event_forwarded_in_f3_format_and_dedupe(env):
    f3 = FakeF3()
    wire(env, f3)
    await env.register(deviceId="D-210", headers=env.staff)
    ev = {"eventId": "E-1", "ts": "2026-12-02T03:14:07Z", "type": "audio_clip", "label": "glass_break",
          "level_db": 92, "durationSec": 3, "description": "Sharp crash of glass"}
    await env.msg("H-1042", "D-210", "event", ev)
    await env.msg("H-1042", "D-210", "event", ev)  # replay after an outage
    assert f3.events[0] == {"eventId": "E-1", "houseId": "H-1042", "deviceId": "D-210", "ts": "2026-12-02T03:14:07Z",
                            "description": "Sharp crash of glass", "levelDb": 92.0, "durationSec": 3.0}
    assert env.rt.bridge.stats["forwarded"] == 1 and env.rt.bridge.stats["duplicates"] == 1


async def test_bridge_rejects_mismatch_and_unknown(env):
    f3 = FakeF3()
    wire(env, f3)
    await env.register(deviceId="D-210", headers=env.staff)
    await env.msg("H-2001", "D-210", "event", {"eventId": "E-2"})           # wrong house in topic
    await env.msg("H-1042", "D-210", "event", {"eventId": "E-3", "houseId": "H-2001"})  # payload disagrees
    await env.msg("H-1042", "D-210", "event", {"label": "x"})              # no eventId
    assert not f3.events and env.rt.bridge.stats["rejected"] == 3


async def test_f3_unknown_device_is_reported_not_retried(env):
    f3 = FakeF3(known=())
    wire(env, f3)
    did = (await env.register()).json()["deviceId"]
    await env.msg("H-1042", did, "event", {"eventId": "E-9", "label": "fall"})
    assert env.rt.bridge.stats["failed"] == 1
    assert any(e["type"] == "event.refused" and e["status"] == 404 for e in env.rt.bus.recent)


async def test_label_only_event_gets_description():
    body = to_f3("H-1042", "D-210", {"eventId": "E", "label": "glass_break", "level_db": 90})
    assert "glass" in body["description"] and body["levelDb"] == 90.0


async def test_offline_device_reported_to_f3(env):
    f3 = FakeF3()
    wire(env, f3)
    await env.register(deviceId="D-210", headers=env.staff)
    await env.beat("D-210")
    await env.msg("H-1042", "D-210", "status", "offline")
    assert await eventually(lambda: asyncio.sleep(0, result=bool(f3.missed)))
    path, body = f3.missed[0]
    assert path == "/devices/D-210/missed" and body["eventId"].startswith("missed-D-210-") and body["offlineSince"]


async def test_f3_down_does_not_break_state_tracking(env):
    def down(request):
        raise httpx.ConnectError("refused")
    http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    env.rt.bus = EventBus(None, "http://f3", "t", http)
    did = (await env.register()).json()["deviceId"]
    await env.beat(did)
    await env.msg("H-1042", did, "status", "offline")
    assert (await env.rt.store.get_device(did))["status"] == "offline"
    for t in list(env.rt.bus._tasks):
        t.cancel()


async def test_fast_forward_leaves_out_offline_since(env):
    f3 = FakeF3()
    wire(env, f3)
    env.rt.bus.f3_fast_forward = True
    await env.register(deviceId="D-210", headers=env.staff)
    await env.beat("D-210")
    await env.msg("H-1042", "D-210", "status", "offline")
    assert await eventually(lambda: asyncio.sleep(0, result=bool(f3.missed)))
    assert "offlineSince" not in f3.missed[0][1]
