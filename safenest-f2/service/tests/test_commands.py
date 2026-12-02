"""V9-V11: commands, ack, retry three times, expiry, Wi-Fi test."""
import asyncio

from conftest import eventually


async def _online(env, **kw):
    did = (await env.register(**kw)).json()["deviceId"]
    await env.online(did)
    return did


async def test_command_offline_is_409_device_offline(env):
    did = (await env.register()).json()["deviceId"]  # registered, never online
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)
    assert r.status_code == 409 and r.json()["error"]["code"] == "DEVICE_OFFLINE"


async def test_command_acked(env):
    did = await _online(env)
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)
    assert r.status_code == 202
    cid = r.json()["commandId"]
    cmd = env.last_cmd(did)
    assert cmd["commandId"] == cid and cmd["expiresAt"] and cmd["schema"] == "sn.cmd/1"
    await env.ack(did)
    c = (await env.c.get(f"/api/v1/commands/{cid}", headers=env.dt)).json()
    assert c["status"] == "acked" and c["attempts"] == 1 and c["ackAt"]


async def test_retries_three_times_then_timeout(env):
    did = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]

    async def done():
        await env.beat(did)
        c = await env.rt.store.get_command(cid)
        return c["status"] == "timeout" and c
    c = await eventually(done, timeout=3)
    assert c and c["attempts"] == 3
    sent = [x for x in env.cmds(did) if x["commandId"] == cid]
    assert len(sent) == 3  # never more than 3 times, same commandId each time


async def test_failed_ack_counts_as_attempt(env):
    did = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]
    await env.ack(did, ok=False, error="busy")
    c = await env.rt.store.get_command(cid)
    assert c["attempts"] == 2 and c["status"] == "sent"
    await env.ack(did, ok=False, error="busy")
    await env.ack(did, ok=False, error="busy")
    c = await env.rt.store.get_command(cid)
    assert c["status"] == "failed" and c["result"]["error"] == "busy"


async def test_duplicate_ack_ignored(env):
    did = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]
    cmd = env.last_cmd(did)
    await env.ack(did, cmd)
    await env.ack(did, cmd, ok=False)
    assert (await env.rt.store.get_command(cid))["status"] == "acked"


async def test_ack_from_other_device_ignored(env):
    a = await _online(env)
    b = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{a}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]
    await env.msg("H-1042", b, "ack", {"commandId": cid, "ok": True})
    assert (await env.rt.store.get_command(cid))["status"] == "sent"


async def test_another_command_running_is_409(env):
    did = await _online(env)
    await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "startStream"}, headers=env.dt)
    assert r.status_code == 409 and r.json()["error"]["code"] == "COMMAND_RUNNING"


async def test_unknown_command_400(env):
    did = await _online(env)
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "selfDestruct"}, headers=env.dt)
    assert r.status_code == 400


async def test_expired_command_not_retried(env):
    env.rt.settings.command_expiry_sec = 0
    did = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]

    async def done():
        c = await env.rt.store.get_command(cid)
        return c["status"] == "timeout" and c
    c = await eventually(done)
    assert c["attempts"] == 1 and c["result"]["error"] == "expired"


async def test_wifi_test_ok(env):
    did = await _online(env)

    async def device():
        for _ in range(100):
            cmd = env.last_cmd(did)
            if cmd and cmd["cmd"] == "wifiTest":
                await env.ack(did, cmd, signalDbm=-48, latencyMs=23, message="connected")
                return
            await asyncio.sleep(0.01)
    task = asyncio.create_task(device())
    r = await env.c.post(f"/api/v1/devices/{did}/wifi-test", json={"ssid": "Lopez-5G", "secret": "x"}, headers=env.dt)
    await task
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "signalDbm": -48, "latencyMs": 23, "message": "connected"}
    assert (await env.rt.store.get_device(did))["wifiSsid"] == "Lopez-5G"


async def test_wifi_test_timeout_408(env):
    did = await _online(env)
    r = await env.c.post(f"/api/v1/devices/{did}/wifi-test", headers=env.dt)
    assert r.status_code == 408 and r.json()["error"]["code"] == "TIMEOUT"


async def test_wifi_test_offline_409(env):
    did = (await env.register()).json()["deviceId"]
    r = await env.c.post(f"/api/v1/devices/{did}/wifi-test", headers=env.dt)
    assert r.status_code == 409


async def test_recover_rearms_inflight_after_restart(env):
    did = await _online(env)
    cid = (await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "reboot"}, headers=env.dt)).json()["commandId"]
    await env.rt.commands.shutdown()  # simulate a restart: timers gone
    await env.rt.commands.recover()

    async def done():
        await env.beat(did)
        return (await env.rt.store.get_command(cid))["status"] == "timeout"
    assert await eventually(done, timeout=3)
