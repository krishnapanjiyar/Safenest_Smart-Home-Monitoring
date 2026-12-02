"""V6-V8: configuration versions, applied only on ack, offline pending, rollback."""
from conftest import eventually


async def _mic(env):
    did = (await env.register()).json()["deviceId"]
    await env.online(did)
    return did


async def test_applied_only_after_ack(env):
    did = await _mic(env)
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 4}, headers=env.dt)
    assert r.status_code == 202 and r.json() == {"version": 2, "applyState": "sent"}
    cmd = env.last_cmd(did)
    assert cmd["cmd"] == "applyConfig" and cmd["config"]["version"] == 2 and cmd["config"]["params"]["sensitivity"] == 4
    cur = (await env.c.get(f"/api/v1/devices/{did}/config", headers=env.dt)).json()
    assert cur["wanted"]["version"] == 2 and cur["applied"]["version"] == 1 and cur["applyState"] == "sent"
    await env.ack(did)
    cur = (await env.c.get(f"/api/v1/devices/{did}/config", headers=env.dt)).json()
    assert cur["applied"]["version"] == 2 and cur["applyState"] == "applied"
    assert any(e["type"] == "device.state" and e.get("applyState") == "applied" for e in env.rt.bus.recent)


async def test_offline_device_gets_pending_then_delivered_on_reconnect(env):
    did = (await env.register()).json()["deviceId"]  # never connected: registered, not online
    await env.online(did)
    dev = await env.rt.store.get_device(did)
    await env.rt.state.go_offline(dev, "test")
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 2}, headers=env.dt)
    assert r.status_code == 202 and r.json()["applyState"] == "pending"
    assert not [c for c in env.cmds(did) if c["cmd"] == "applyConfig"]
    await env.beat(did)  # device is back
    cmd = env.last_cmd(did)
    assert cmd["cmd"] == "applyConfig" and cmd["config"]["version"] == 2
    await env.ack(did)
    assert (await env.rt.store.get_device(did))["appliedVersion"] == 2


async def test_old_version_is_409(env):
    did = await _mic(env)
    await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 4}, headers=env.dt)
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 5}, headers=env.dt)
    assert r.status_code == 409 and r.json()["error"]["details"]["currentVersion"] == 2


async def test_invalid_values_400(env):
    did = await _mic(env)
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 9, "camera": "on"},
                        headers=env.dt)
    assert r.status_code == 400
    assert set(r.json()["error"]["details"]["fields"]) == {"sensitivity", "camera"}


async def test_camera_lock_in_bedroom_is_403(env):
    r = await env.register(type_="camera", room="R-BED")
    did = r.json()["deviceId"]
    await env.online(did)
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "camera": "on"}, headers=env.dt)
    assert r.status_code == 403


async def test_start_stream_refused_when_camera_locked(env):
    did = (await env.register(type_="camera", room="R-BED")).json()["deviceId"]
    await env.online(did)
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "startStream"}, headers=env.dt)
    assert r.status_code == 403


async def test_history_and_rollback_makes_new_version(env):
    did = await _mic(env)
    await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 5}, headers=env.dt)
    await env.ack(did)
    r = await env.c.post(f"/api/v1/devices/{did}/config/rollback", json={"toVersion": 1}, headers=env.dt)
    assert r.status_code == 202 and r.json()["version"] == 3 and r.json()["rolledBackFrom"] == 1
    await env.ack(did)
    hist = (await env.c.get(f"/api/v1/devices/{did}/config?history=true", headers=env.dt)).json()
    assert [h["version"] for h in hist["items"]] == [3, 2, 1]
    assert hist["items"][0]["params"]["sensitivity"] == 3
    assert hist["items"][0]["diff"] == {"sensitivity": [5, 3]}
    assert hist["appliedVersion"] == 3
    r = await env.c.post(f"/api/v1/devices/{did}/config/rollback", json={"toVersion": 42}, headers=env.dt)
    assert r.status_code == 404


async def test_owner_reads_state_not_config_and_cannot_change(env):
    did = await _mic(env)
    assert (await env.c.get(f"/api/v1/devices/{did}/config", headers=env.owner)).status_code == 403
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 2}, headers=env.owner)
    assert r.status_code == 403


async def test_scoped_dashboard_service_may_configure(env):
    did = await _mic(env)
    svc = env.h("service", ["H-1042"], "f1-dashboard")
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 2}, headers=svc)
    assert r.status_code == 202
    other = env.h("service", ["H-2001"], "f1-dashboard")
    r = await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 2, "sensitivity": 3}, headers=other)
    assert r.status_code == 404


async def test_no_ack_marks_config_failed(env):
    did = await _mic(env)
    await env.c.put(f"/api/v1/devices/{did}/config", json={"version": 1, "sensitivity": 4}, headers=env.dt)

    async def failed():
        await env.beat(did)  # keep it online while the timers run
        c = await env.rt.store.get_config(did, 2)
        return c["state"] == "failed"
    assert await eventually(failed, timeout=3)
    assert len([c for c in env.cmds(did) if c["cmd"] == "applyConfig"]) == 3
