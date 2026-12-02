import pytest


@pytest.mark.asyncio
async def test_replay_returns_duplicate(client, staff_token, unique_id):
    body = {
        "event_id": unique_id("ev-idem"),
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
    assert r1.status_code == 201, r1.text
    assert r2.json().get("duplicate") is True
    assert r1.json()["alert_id"] == r2.json()["alert_id"]


@pytest.mark.asyncio
async def test_second_event_merges_into_open_alert(client, staff_token, unique_id):
    """Two distinct events, same house and type, inside the merge window.

    The event_type is unique per run as well as the event_id: an alert left
    open by an earlier run would still be inside the 10-minute window, so a
    fixed type makes the first event merge instead of creating.
    """
    base = {
        "house_id": "H-1042",
        "device_id": "D-2210",
        "event_type": unique_id("merge_probe"),
        "severity": "warning",
        "confidence": 0.8,
    }
    headers = {"Authorization": f"Bearer {staff_token}"}
    async with client as ac:
        r1 = await ac.post(
            "/api/v1/alert-events/apply",
            headers=headers, json={**base, "event_id": unique_id("ev-m1")},
        )
        r2 = await ac.post(
            "/api/v1/alert-events/apply",
            headers=headers, json={**base, "event_id": unique_id("ev-m2")},
        )
    assert r1.json()["result"]["merged"] is False
    assert r2.json()["result"]["merged"] is True
    assert r1.json()["alert_id"] == r2.json()["alert_id"]


@pytest.mark.asyncio
async def test_mongo_insert_once(client, staff_token, unique_id):
    body = {
        "event_id": unique_id("ev-mongo"),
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


@pytest.mark.asyncio
async def test_concurrent_replays_return_one_alert(client, staff_token, unique_id):
    """Twelve simultaneous replays of one event_id must agree.

    F3 retries on timeout and can have several retries in flight. Before the
    ON CONFLICT handling, the losers of the receipt-insert race surfaced a
    unique-violation as a 500.
    """
    import asyncio
    body = {
        "event_id": unique_id("ev-race"),
        "house_id": "H-1042",
        "device_id": "D-2210",
        "event_type": unique_id("race"),
        "severity": "emergency",
        "confidence": 0.9,
    }
    headers = {"Authorization": f"Bearer {staff_token}"}
    async with client as ac:
        results = await asyncio.gather(*[
            ac.post("/api/v1/alert-events/apply", headers=headers, json=body)
            for _ in range(12)
        ])
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["alert_id"] for r in results}) == 1


@pytest.mark.asyncio
async def test_concurrent_distinct_events_merge_into_one(client, staff_token, unique_id):
    """A burst of distinct events for one house+type must yield ONE alert.

    Guards the advisory lock: without it every transaction sees no open alert
    and inserts its own, so a burst of 8 produced up to 8 separate alerts.
    """
    import asyncio
    event_type = unique_id("burst")
    headers = {"Authorization": f"Bearer {staff_token}"}
    bodies = [{
        "event_id": unique_id("ev-burst"),
        "house_id": "H-1042",
        "device_id": "D-2210",
        "event_type": event_type,
        "severity": "warning",
        "confidence": 0.8,
    } for _ in range(8)]
    async with client as ac:
        results = await asyncio.gather(*[
            ac.post("/api/v1/alert-events/apply", headers=headers, json=b)
            for b in bodies
        ])
        assert {r.status_code for r in results} == {201}
        alert_ids = {r.json()["alert_id"] for r in results}
        assert len(alert_ids) == 1, f"burst created {len(alert_ids)} alerts"

        listed = await ac.get(
            f"/api/v1/alerts?house_id=H-1042&size=200", headers=headers,
        )
    row = [a for a in listed.json()["items"] if a["alert_id"] in alert_ids][0]
    assert row["count"] == 8, f"expected count 8, got {row['count']}"
