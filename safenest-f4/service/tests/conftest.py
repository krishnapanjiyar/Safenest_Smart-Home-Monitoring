"""Test fixtures.

The service reads its configuration at import time, so every env var the app
needs must be set before `app.main` is imported. Defaults point at the ports
published by docker-compose.yml, so `docker compose up -d` then `pytest -v`
works from the host with no extra setup.
"""
import os

os.environ.setdefault("JWT_SECRET", "demo-secret-change-me")
os.environ.setdefault(
    "PG_DSN", "postgresql://safenest_app:safenest_app@localhost:5432/safenest"
)
os.environ.setdefault("MONGO_URI", "mongodb://localhost:27018")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from jose import jwt

JWT_SECRET = os.environ["JWT_SECRET"]


def _token(sub: str, role: str, houses: list[str]) -> str:
    return jwt.encode(
        {"sub": sub, "role": role, "houses": houses},
        JWT_SECRET, algorithm="HS256",
    )


@pytest.fixture
def staff_token():
    return _token("1", "staff", [])


@pytest.fixture
def owner_token():
    return _token("2", "owner", ["H-1042"])


@pytest.fixture
def stranger_token():
    return _token("3", "owner", ["H-9999"])


@pytest.fixture
def unique_id():
    """Fresh id per test run.

    The idempotency tests assert on the FIRST write of an event_id, so a fixed
    id passes once and fails on every later run against the same database.
    """
    return lambda prefix: f"{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture(autouse=True)
async def _reset_connection_pools():
    """Drop pooled connections between tests.

    `db.pg_pool()` caches one asyncpg pool in a module global, and the redis
    client builds its own pool lazily. Both bind their connections to the
    event loop that created them, and pytest-asyncio gives each test a fresh
    loop — so without this the second test to touch a database dies with
    "another operation is in progress". Production runs one long-lived loop
    and is unaffected.
    """
    yield
    from app import db
    if db._pool is not None:
        await db._pool.close()
        db._pool = None
    try:
        await db.r.connection_pool.disconnect()
    except Exception:
        pass


@pytest.fixture
def client():
    # httpx >= 0.28 removed the `app=` shortcut; ASGITransport is the
    # supported way to drive an ASGI app in-process.
    from app.main import app
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
