import os
import pytest
from jose import jwt

JWT_SECRET = os.environ.get("JWT_SECRET", "demo-secret-change-me")

@pytest.fixture
def staff_token():
    return jwt.encode(
        {"sub": "1", "role": "staff", "houses": []},
        JWT_SECRET, algorithm="HS256",
    )

@pytest.fixture
def owner_token():
    return jwt.encode(
        {"sub": "2", "role": "owner", "houses": ["H-1042"]},
        JWT_SECRET, algorithm="HS256",
    )

@pytest.fixture
def stranger_token():
    return jwt.encode(
        {"sub": "3", "role": "owner", "houses": ["H-9999"]},
        JWT_SECRET, algorithm="HS256",
    )

@pytest.fixture
def client():
    from httpx import AsyncClient
    from app.main import app
    return AsyncClient(app=app, base_url="http://test")
