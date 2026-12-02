import pytest

@pytest.mark.asyncio
async def test_stranger_cannot_apply_event_to_other_house(
    client, stranger_token
):
    async with client as ac:
        r = await ac.post(
            "/api/v1/alert-events/apply",
            headers={"Authorization": f"Bearer {stranger_token}"},
            json={
                "event_id": "ev-x",
                "house_id": "H-1042",
                "event_type": "glass_break",
                "severity": "emergency",
                "confidence": 0.9,
            },
        )
    assert r.status_code == 403

@pytest.mark.asyncio
async def test_owner_cannot_read_audit_log(client, owner_token):
    async with client as ac:
        r = await ac.get(
            "/api/v1/audit-logs",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
    assert r.status_code == 403

@pytest.mark.asyncio
async def test_missing_token_rejected(client):
    async with client as ac:
        r = await ac.get("/api/v1/houses")
    assert r.status_code in (401, 422)


@pytest.mark.asyncio
async def test_owner_list_houses_excludes_other_tenants(client, stranger_token):
    """The listing endpoint must not return houses outside the token.

    This is the regression test for the leak: `GET /houses` had no filter of
    its own and relied entirely on RLS, which was silently inactive because
    the service connected as the table owner.
    """
    async with client as ac:
        r = await ac.get(
            "/api/v1/houses",
            headers={"Authorization": f"Bearer {stranger_token}"},
        )
    assert r.status_code == 200, r.text
    returned = {h["house_id"] for h in r.json()["items"]}
    assert returned <= {"H-9999"}, f"leaked houses: {returned - {'H-9999'}}"


@pytest.mark.asyncio
async def test_owner_list_alerts_excludes_other_tenants(client, stranger_token):
    async with client as ac:
        r = await ac.get(
            "/api/v1/alerts",
            headers={"Authorization": f"Bearer {stranger_token}"},
        )
    assert r.status_code == 200, r.text
    houses = {a["house_id"] for a in r.json()["items"]}
    assert houses <= {"H-9999"}, f"leaked alerts from: {houses - {'H-9999'}}"
