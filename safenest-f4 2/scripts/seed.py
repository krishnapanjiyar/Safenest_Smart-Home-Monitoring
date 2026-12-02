"""Seed demo users and one house; print JWTs for the demo."""
import asyncio
import asyncpg
from jose import jwt
from passlib.hash import bcrypt

PG = "postgresql://safenest:safenest@localhost:5432/safenest"
SECRET = "demo-secret-change-me"

async def main():
    c = await asyncpg.connect(PG)
    try:
        sid = await c.fetchval(
            "INSERT INTO users(email,password_hash,role) "
            "VALUES($1,$2,'staff') "
            "ON CONFLICT (email) DO UPDATE SET role='staff' "
            "RETURNING user_id",
            "staff@safenest.io", bcrypt.hash("demo"),
        )
        oid = await c.fetchval(
            "INSERT INTO users(email,password_hash,role) "
            "VALUES($1,$2,'owner') "
            "ON CONFLICT (email) DO UPDATE SET role='owner' "
            "RETURNING user_id",
            "maria@example.com", bcrypt.hash("demo"),
        )
        await c.execute(
            "INSERT INTO houses(house_id,owner_id,name,address_line,"
            "city,state,zip,lat,lng) "
            "VALUES('H-1042',$1,'Lopez home','120 S 10th St','San Jose',"
            "'CA','95112',37.3361,-121.8800) "
            "ON CONFLICT (house_id) DO NOTHING",
            oid,
        )
    finally:
        await c.close()

    staff_tok = jwt.encode(
        {"sub": str(sid), "role": "staff", "houses": []},
        SECRET, algorithm="HS256",
    )
    owner_tok = jwt.encode(
        {"sub": str(oid), "role": "owner", "houses": ["H-1042"]},
        SECRET, algorithm="HS256",
    )
    print("\n=== Copy these tokens ===\n")
    print(f'export STAFF_TOKEN="{staff_tok}"')
    print(f'export OWNER_TOKEN="{owner_tok}"')
    print()

asyncio.run(main())
