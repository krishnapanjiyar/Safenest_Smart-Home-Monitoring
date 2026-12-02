"""V1-V5, V13: registration, listing, update, delete, credentials, tenant isolation."""
import json


async def test_register_returns_credentials_and_provisions(env):
    r = await env.register()
    assert r.status_code == 201, r.text
    body = r.json()
    did = body["deviceId"]
    assert body["configVersion"] == 1
    assert body["mqtt"]["username"] == did and body["mqtt"]["key"].startswith("k_")
    assert body["mqtt"]["topicPrefix"] == f"sn/H-1042/{did}"
    # broker user with an access rule limited to the device prefix
    assert env.admin.users[did]["acl"] == f"sn/H-1042/{did}"
    # key stored only as a hash
    dev = await env.rt.store.get_device(did)
    assert dev["credKeyHash"].startswith("sha256:") and body["mqtt"]["key"] not in dev["credKeyHash"]
    # first config published retained on /provision
    prov = [(t, p, retain) for t, p, _, retain in env.pub.sent if t.endswith("/provision")]
    assert prov and prov[0][2] is True
    assert prov[0][1]["config"]["params"]["sampleRate"] == 16000
    assert prov[0][1]["wifi"]["ssid"] == "Lopez-Home"


async def test_gateway_gets_house_prefix(env):
    r = await env.register(type_="gateway", room=None)
    assert r.status_code == 201, r.text
    assert env.admin.users[r.json()["deviceId"]]["acl"] == "sn/H-1042"


async def test_owner_cannot_register(env):
    r = await env.register(headers=env.owner)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"


async def test_device_team_only_on_assigned_house(env):
    other = env.h("device_team", ["H-2001"], "tech2")
    r = await env.register(headers=other)
    assert r.status_code == 403


async def test_serial_already_used(env):
    await env.register(serial="SNM2-00931")
    r = await env.register(serial="SNM2-00931")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "CONFLICT"


async def test_room_must_belong_to_house(env):
    r = await env.register(room="R-LIV")  # room of H-2001
    assert r.status_code == 400


async def test_no_camera_in_bathroom(env):
    r = await env.register(type_="camera", room="R-BATH")
    assert r.status_code == 400
    assert "roomId" in r.json()["error"]["details"]["fields"]


async def test_bad_type_is_400_with_error_body(env):
    r = await env.c.post("/api/v1/houses/H-1042/devices", json={"type": "toaster", "model": "x", "serial": "abc"},
                         headers=env.dt)
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "BAD_REQUEST" and err["requestId"] and "fields" in err["details"]


async def test_idempotency_key_returns_first_result(env):
    h = {**env.dt, "Idempotency-Key": "abc-1"}
    r1 = await env.register(serial="SER-IDEM", headers=h)
    r2 = await env.register(serial="SER-IDEM", headers=h)
    assert r1.status_code == r2.status_code == 201
    assert r1.json() == r2.json()


async def test_staff_can_import_fixed_id_device_team_cannot(env):
    r = await env.register(deviceId="D-210", headers=env.staff)
    assert r.status_code == 201 and r.json()["deviceId"] == "D-210"
    r = await env.register(deviceId="D-999", headers=env.dt)
    assert r.status_code == 400


async def test_broker_down_means_no_record(env):
    env.admin.fail_next = True
    r = await env.register(serial="SER-BROKER")
    assert r.status_code == 503
    assert await env.rt.store.device_by_serial("SER-BROKER") is None


async def test_list_joins_live_state(env):
    did = (await env.register()).json()["deviceId"]
    await env.online(did)
    r = await env.c.get("/api/v1/houses/H-1042/devices", headers=env.owner)
    assert r.status_code == 200
    item = next(i for i in r.json()["items"] if i["deviceId"] == did)
    assert item["state"] == "online" and item["signalDbm"] == -55 and item["configVersion"] == 1
    r = await env.c.get("/api/v1/houses/H-1042/devices?status=offline", headers=env.owner)
    assert all(i["state"] == "offline" for i in r.json()["items"])
    assert {"items", "page", "size", "total"} <= set(r.json())


async def test_other_house_cannot_see_device(env):
    did = (await env.register()).json()["deviceId"]
    stranger = env.h("owner", ["H-2001"], "chen")
    assert (await env.c.get(f"/api/v1/devices/{did}", headers=stranger)).status_code == 404
    assert (await env.c.get("/api/v1/houses/H-1042/devices", headers=stranger)).status_code == 403


async def test_missing_token_is_401(env):
    r = await env.c.get("/api/v1/houses/H-1042/devices")
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_update_with_version_check(env):
    did = (await env.register()).json()["deviceId"]
    r = await env.c.put(f"/api/v1/devices/{did}", json={"version": 1, "name": "Kitchen mic"}, headers=env.dt)
    assert r.status_code == 200 and r.json()["name"] == "Kitchen mic" and r.json()["version"] == 2
    r = await env.c.put(f"/api/v1/devices/{did}", json={"version": 1, "name": "stale"}, headers=env.dt)
    assert r.status_code == 409


async def test_target_firmware_sends_update_when_online(env):
    did = (await env.register()).json()["deviceId"]
    await env.online(did)
    r = await env.c.put(f"/api/v1/devices/{did}", json={"version": 1, "targetFirmware": "1.1.0"}, headers=env.dt)
    assert r.status_code == 200
    cmd = env.last_cmd(did)
    assert cmd["cmd"] == "update" and cmd["args"]["firmware"] == "1.1.0"
    await env.ack(did, firmware="1.1.0")
    assert (await env.rt.store.get_device(did))["firmware"] == "1.1.0"


async def test_delete_revokes_and_keeps_history(env):
    did = (await env.register()).json()["deviceId"]
    await env.online(did)
    r = await env.c.delete(f"/api/v1/devices/{did}?reason=replaced unit", headers=env.dt)
    assert r.status_code == 204
    assert did not in env.admin.users
    assert env.last_cmd(did)["cmd"] == "decommission"
    dev = await env.rt.store.get_device(did)
    assert dev["status"] == "closed" and dev["closeReason"] == "replaced unit" and dev["credKeyHash"] is None
    # telemetry from a closed device is ignored
    await env.beat(did)
    assert (await env.rt.store.get_device(did))["status"] == "closed"
    audit = await env.rt.store.list_audit("H-1042")
    assert any(a["action"] == "device.delete" for a in audit)


async def test_delete_requires_reason_and_refuses_while_streaming(env):
    did = (await env.register()).json()["deviceId"]
    await env.online(did)
    assert (await env.c.delete(f"/api/v1/devices/{did}", headers=env.dt)).status_code == 400
    r = await env.c.post(f"/api/v1/devices/{did}/commands", json={"cmd": "startStream"}, headers=env.dt)
    assert r.status_code == 202
    await env.ack(did)
    r = await env.c.delete(f"/api/v1/devices/{did}?reason=old", headers=env.dt)
    assert r.status_code == 409 and r.json()["error"]["code"] == "STREAM_RUNNING"


async def test_rotate_credentials(env):
    did = (await env.register()).json()["deviceId"]
    before = env.admin.users[did]["password"]
    r = await env.c.post(f"/api/v1/devices/{did}/credentials/rotate", headers=env.dt)
    assert r.status_code == 200 and r.json()["key"] != before
    assert env.admin.users[did]["password"] == r.json()["key"]


async def test_device_view_has_versions(env):
    did = (await env.register()).json()["deviceId"]
    r = await env.c.get(f"/api/v1/devices/{did}", headers=env.owner)
    v = r.json()
    assert v["state"] == "registered" and v["appliedVersion"] == 0 and v["wantedVersion"] == 1
    assert "credKeyHash" not in json.dumps(v)


async def test_demo_tokens_off_by_default(env):
    assert (await env.c.get("/api/v1/demo/tokens")).status_code == 404
    env.rt.settings.demo_tokens = True
    toks = (await env.c.get("/api/v1/demo/tokens")).json()
    r = await env.c.get("/api/v1/houses/H-1042/devices", headers={"Authorization": "Bearer " + toks["owner"]})
    assert r.status_code == 200
