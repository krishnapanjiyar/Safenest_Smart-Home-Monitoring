import pytest

@pytest.mark.asyncio
async def test_root_ok(client):
    async with client as ac:
        r = await ac.get("/")
    assert r.status_code == 200
    assert r.json()["component"] == "F4"

@pytest.mark.asyncio
async def test_health_reports_deps(client):
    async with client as ac:
        r = await ac.get("/api/v1/health")
    assert r.status_code == 200
    assert set(r.json()["deps"].keys()) == {"postgres", "mongo", "redis"}
