"""Bearer-token context, compatible with the F4 tokens.

Claims: sub (user id), role, houses (list of house ids).
Roles used by the device manager (design 2.1):
  device_team (dt) - may change devices of the houses assigned to the user
  staff (st)       - all houses
  owner (ow)       - read only, own houses
  service (sv)     - other components; scoped to the houses in the token
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Header, Request
from jose import JWTError, jwt

from .errors import ApiError

ROLES = {"device_team", "staff", "owner", "service"}
ROLE_ALIASES = {"dt": "device_team", "st": "staff", "ow": "owner", "sv": "service", "device-team": "device_team"}


@dataclass
class User:
    user_id: str
    role: str
    houses: list[str] = field(default_factory=list)

    @property
    def is_staff(self) -> bool:
        return self.role == "staff"

    def can_read(self, house_id: str) -> bool:
        return self.is_staff or house_id in self.houses

    def can_write(self, house_id: str) -> bool:
        """Register, update, delete, command: device team on assigned houses, or staff."""
        if self.is_staff:
            return True
        return self.role == "device_team" and house_id in self.houses

    def can_configure(self, house_id: str) -> bool:
        """V7 also allows the scoped dashboard service (delegated configuration)."""
        if self.can_write(house_id):
            return True
        return self.role == "service" and house_id in self.houses


SYSTEM = User("system", "staff", [])


def decode(token: str, secret: str) -> User:
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"])
        role = ROLE_ALIASES.get(claims["role"], claims["role"])
        if role not in ROLES:
            raise ApiError(401, f"unknown role {role}")
        return User(str(claims["sub"]), role, list(claims.get("houses", [])))
    except (JWTError, KeyError, TypeError):
        raise ApiError(401, "Token missing, invalid or expired")


def mint(secret: str, sub: str, role: str, houses: list[str] | None = None, ttl_sec: int | None = None) -> str:
    import time

    claims: dict = {"sub": sub, "role": role, "houses": houses or []}
    if ttl_sec:
        claims["exp"] = int(time.time()) + ttl_sec
    return jwt.encode(claims, secret, algorithm="HS256")


async def current_user(request: Request, authorization: str | None = Header(default=None)) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError(401, "Missing bearer token")
    return decode(authorization.split(" ", 1)[1].strip(), request.app.state.rt.settings.jwt_secret)
