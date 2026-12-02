import os
from fastapi import Header, HTTPException
from jose import jwt, JWTError

JWT_SECRET = os.environ["JWT_SECRET"]

class Ctx:
    def __init__(self, user_id: str, role: str, house_ids: list[str]):
        self.user_id = user_id
        self.role = role
        self.house_ids = house_ids

    def allows(self, hid: str) -> bool:
        return self.role == "staff" or hid in self.house_ids

async def context(authorization: str = Header(...)) -> Ctx:
    try:
        token = authorization.removeprefix("Bearer ").strip()
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return Ctx(claims["sub"], claims["role"], claims.get("houses", []))
    except (JWTError, KeyError, AttributeError):
        raise HTTPException(401, "invalid token")

async def set_tenant(conn, ctx: Ctx) -> None:
    await conn.execute("SELECT set_config('app.role', $1, true)", ctx.role)
    await conn.execute(
        "SELECT set_config('app.house_ids', $1, true)",
        ",".join(ctx.house_ids),
    )
