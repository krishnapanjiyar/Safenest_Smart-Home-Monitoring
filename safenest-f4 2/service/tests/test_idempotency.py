import pytest

@pytest.mark.asyncio
async def test_replay_returns_duplicate(client, staff_token):
    body = {
        "event_id": "ev-idem-001",
        "house_id": "H-1042",
        "device_id": "D-2210",
        "event_type": "glass_break",
        "severity": "emergency",
        "confidence": 0.91,
    }
    headers = {"Authorization": f"Bearer {staff_token}"}
    async with client as ac:
        r1 = await ac.post("/api/v1/alert-events/apply", headers=headers, json=body)
        r2 = await ac.post("/api/v1/alert-events/apply", headers=headers, json=body)
    assert r1.status_code == 201
    assert r2.json().get("duplicate") is True
    assert r1.json()["alert_id"] == r2.json()["alert_id"]

@pytest.mark.asyncio
async def test_mongo_insert_once(client, staff_token):
    body = {
        "event_id": "ev-idem-mongo-001",
        "house_id": "H-1042",
        "device_id": "D-2210",
        "label": "cough",
        "confidence": 0.7,
    }
    headers = {"Authorization": f"Bearer {staff_token}"}
    async with client as ac:
        r1 = await ac.post("/api/v1/events", headers=headers, json=body)
        r2 = await ac.post("/api/v1/events", headers=headers, json=body)
    assert r1.json()["stored"] is True
    assert r2.json().get("duplicate") is True
