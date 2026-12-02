"""F4Gateway against a mock data management API: paths, 409 mapping, retry, circuit breaker."""
import json

import httpx
import pytest

from app.errors import ApiError, UpstreamError
from app.f4_gateway import CircuitBreaker, F4Store


def store_with(handler):
    return F4Store("http://f4/api/v1", "tok", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_create_device_posts_to_p5():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path, req.headers.get("Authorization")))
        return httpx.Response(201, json=json.loads(req.content))
    s = store_with(h)
    d = await s.create_device({"deviceId": "D-1", "houseId": "H-1042", "serial": "S1"})
    assert d["deviceId"] == "D-1"
    assert seen == [("POST", "/api/v1/devices", "Bearer tok")]


async def test_serial_conflict_maps_to_409():
    s = store_with(lambda req: httpx.Response(409, json={"detail": "serial"}))
    with pytest.raises(ApiError) as e:
        await s.create_device({"deviceId": "D-1", "houseId": "H", "serial": "S"})
    assert e.value.status == 409


async def test_reads_retry_once_writes_do_not():
    calls = {"GET": 0, "POST": 0}

    def h(req):
        calls[req.method] += 1
        return httpx.Response(503)
    s = store_with(h)
    with pytest.raises(UpstreamError):
        await s.get_device("D-1")
    with pytest.raises(UpstreamError) as e:
        await s.save_telemetry({"deviceId": "D-1"})
    assert calls == {"GET": 2, "POST": 1}
    assert e.value.status == 502


async def test_breaker_opens_after_5_failures():
    b = CircuitBreaker(failures=5, window=30, open_for=30)
    for _ in range(5):
        assert b.allow()
        b.fail()
    assert not b.allow()


async def test_rooms_from_p4():
    def h(req):
        assert req.url.path == "/api/v1/houses/H-1042/rooms"
        return httpx.Response(200, json={"rooms": [{"roomId": "R-BATH", "type": "Bathroom", "cameraOn": False}]})
    rooms = await store_with(h).list_rooms("H-1042")
    assert rooms == [{"roomId": "R-BATH", "houseId": "H-1042", "name": None, "roomType": "bathroom",
                      "cameraAllowed": False}]
