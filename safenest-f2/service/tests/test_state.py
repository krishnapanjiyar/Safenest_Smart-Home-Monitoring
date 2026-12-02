"""F2.8 state tracking: heartbeats, degraded, offline sweep, last will, device.missed, V12, V14."""
import asyncio
import json

import fakeredis.aioredis
import pytest_asyncio

from app.cache import StateCache
from app.events import EventBus


async def _dev(env, **kw):
    return (await env.register(**kw)).json()["deviceId"]


def events(env, type_):
    return [e for e in env.rt.bus.recent if e.get("type") == type_]


async def test_first_heartbeat_makes_device_online(env):
    did = await _dev(env)
    await env.beat(did)
    v = (await env.c.get(f"/api/v1/devices/{did}", headers=env.owner)).json()
    assert v["state"] == "online" and v["lastSeen"]
    ev = events(env, "device.state")[0]
    assert ev["deviceId"] == did and ev["state"] == "online" and ev["channel"] == "evt:house:H-1042"


async def test_weak_signal_or_battery_is_degraded_and_recovers(env):
    did = await _dev(env)
    await env.beat(did, signalDbm=-85)
    assert (await env.rt.state.state_of(await env.rt.store.get_device(did)))["state"] == "degraded"
    await env.beat(did, signalDbm=-50, battery=10)
    assert (await env.rt.state.state_of(await env.rt.store.get_device(did)))["state"] == "degraded"
    await env.beat(did)
    assert (await env.rt.state.state_of(await env.rt.store.get_device(did)))["state"] == "online"


async def test_sweep_marks_silent_device_offline_and_sends_missed(env):
    did = await _dev(env)
    await env.beat(did)
    assert await env.rt.state.sweep() == 0
    await asyncio.sleep(1.2)  # offline_after_sec = 1 in tests
    assert await env.rt.state.sweep() == 1
    assert (await env.rt.store.get_device(did))["status"] == "offline"
    missed = events(env, "device.missed")
    assert missed and missed[0]["deviceId"] == did and missed[0]["channel"] == "evt:device:missed"
    assert {"eventId", "houseId", "lastSeen", "offlineSince"} <= set(missed[0])
    assert await env.rt.state.sweep() == 0  # only once


async def test_last_will_offline(env):
    did = await _dev(env)
    await env.beat(did)
    await env.msg("H-1042", did, "status", "offline")
    assert (await env.rt.store.get_device(did))["status"] == "offline"
    await env.beat(did)
    assert (await env.rt.store.get_device(did))["status"] == "online"


async def test_spoofed_house_in_topic_is_ignored(env):
    did = await _dev(env)
    await env.beat(did, house="H-2001")
    assert (await env.rt.store.get_device(did))["status"] == "registered"


async def test_state_history_v12(env):
    did = await _dev(env)
    for s in (-50, -60, -85):
        await env.beat(did, signalDbm=s)
    r = await env.c.get(f"/api/v1/devices/{did}/state", headers=env.owner)
    series = r.json()["series"]
    assert [p["signalDbm"] for p in series] == [-50, -60, -85]
    assert series[-1]["state"] == "degraded"


async def test_gateway_state_v14(env):
    gw = (await env.register(type_="gateway", room=None)).json()["deviceId"]
    await env.beat(gw, outboxSize=12, lastSync="2026-12-02T10:00:00Z", linkState="buffering")
    r = await env.c.get("/api/v1/houses/H-1042/gateway", headers=env.dt)
    assert r.status_code == 200
    assert r.json()["bufferedItems"] == 12 and r.json()["linkState"] == "buffering"


async def test_health_v15(env):
    r = await env.c.get("/health")
    assert r.status_code == 200 and r.json()["component"] == "F2"


# ------------------------------------------------------------ Redis paths
@pytest_asyncio.fixture
async def fake_redis():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    yield r
    await r.aclose()


async def test_state_cache_redis_key_and_ttl(fake_redis):
    c = StateCache(fake_redis, ttl_sec=300)
    await c.set("D-1", {"state": "online"})
    assert json.loads(await fake_redis.get("dev:state:D-1"))["state"] == "online"
    assert 0 < await fake_redis.ttl("dev:state:D-1") <= 300
    assert await c.active_ids() == ["D-1"]


async def test_event_bus_publishes_on_redis_channels(fake_redis):
    bus = EventBus(fake_redis)
    ps = fake_redis.pubsub()
    await ps.subscribe("evt:house:H-1042", "evt:device:missed")
    await ps.get_message(timeout=0.1)
    await ps.get_message(timeout=0.1)
    dev = {"deviceId": "D-1", "houseId": "H-1042"}
    await bus.device_state(dev, {"state": "offline", "lastSeen": "t"})
    await bus.device_missed(dev, "missed-D-1-1", "t", "t2")
    got = []
    for _ in range(10):
        m = await ps.get_message(timeout=0.2, ignore_subscribe_messages=True)
        if m:
            got.append((m["channel"], json.loads(m["data"])["type"]))
    assert ("evt:house:H-1042", "device.state") in got and ("evt:device:missed", "device.missed") in got
    await ps.aclose()


async def test_missed_is_repeated_while_offline_and_stops_when_back(env):
    env.rt.settings.missed_repeat_sec = 0
    did = await _dev(env)
    await env.beat(did)
    await env.msg("H-1042", did, "status", "offline")
    await env.rt.state.sweep()
    missed = events(env, "device.missed")
    assert len(missed) == 2 and missed[0]["eventId"] == missed[1]["eventId"]
    await env.beat(did)
    await env.rt.state.sweep()
    assert len(events(env, "device.missed")) == 2


async def test_gateway_default_heartbeat_follows_settings(env):
    env.rt.settings.heartbeat_sec = 5
    gw = (await env.register(type_="gateway", room=None)).json()["deviceId"]
    assert (await env.rt.store.get_config(gw, 1))["params"]["heartbeatSec"] == 5
