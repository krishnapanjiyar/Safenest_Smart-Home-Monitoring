import json
import uuid
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from ..db import pg_pool, r
from ..tenant import context, set_tenant, Ctx

IDEMPOTENCY_TTL_SECONDS = 24 * 3600

router = APIRouter()

class HouseIn(BaseModel):
    name: str
    address_line: str
    city: str
    state: str
    zip: str
    lat: float | None = None
    lng: float | None = None

@router.get("/houses")
async def list_houses(
    ctx: Ctx = Depends(context), page: int = 1, size: int = 50
):
    size = min(size, 200)
    pool = await pg_pool()
    async with pool.acquire() as c:
        async with c.transaction():
            await set_tenant(c, ctx)
            # Explicit tenant filter in addition to Postgres RLS. RLS is
            # the backstop; this keeps the guarantee visible in the code
            # and independent of how the DB role is configured.
            if ctx.role == "staff":
                rows = await c.fetch(
                    "SELECT house_id, name, city, status, version "
                    "FROM houses ORDER BY house_id LIMIT $1 OFFSET $2",
                    size, (page - 1) * size,
                )
            else:
                rows = await c.fetch(
                    "SELECT house_id, name, city, status, version "
                    "FROM houses WHERE house_id = ANY($1::text[]) "
                    "ORDER BY house_id LIMIT $2 OFFSET $3",
                    ctx.house_ids, size, (page - 1) * size,
                )
    return {"items": [dict(r) for r in rows], "page": page, "size": size}

@router.get("/houses/{house_id}")
async def get_house(house_id: str, ctx: Ctx = Depends(context)):
    if not ctx.allows(house_id):
        raise HTTPException(403, "forbidden")
    pool = await pg_pool()
    async with pool.acquire() as c:
        async with c.transaction():
            await set_tenant(c, ctx)
            row = await c.fetchrow(
                "SELECT house_id,name,address_line,city,state,zip,"
                "lat,lng,status,version FROM houses WHERE house_id=$1",
                house_id,
            )
    if not row:
        raise HTTPException(404, "not found")
    return dict(row)

@router.post("/houses", status_code=201)
async def create_house(
    body: HouseIn,
    ctx: Ctx = Depends(context),
    idempotency_key: str | None = Header(None),
):
    if ctx.role not in ("staff", "owner"):
        raise HTTPException(403, "forbidden")

    # Idempotency-Key: a retried create returns the first result instead of
    # making a second house. Keyed per caller so keys cannot collide across
    # tenants. SET NX is the claim; the stored value is the response.
    rkey = None
    if idempotency_key:
        rkey = f"idem:house:{ctx.user_id}:{idempotency_key}"
        claimed = await r.set(rkey, "", nx=True, ex=IDEMPOTENCY_TTL_SECONDS)
        if not claimed:
            prior = await r.get(rkey)
            if prior:
                return json.loads(prior)
            raise HTTPException(409, "request with this Idempotency-Key is in flight")

    hid = f"H-{uuid.uuid4().hex[:6].upper()}"
    try:
        pool = await pg_pool()
        async with pool.acquire() as c:
            async with c.transaction():
                await set_tenant(c, ctx)
                await c.execute(
                    "INSERT INTO houses(house_id,name,address_line,city,"
                    "state,zip,lat,lng) VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                    hid, body.name, body.address_line, body.city,
                    body.state, body.zip, body.lat, body.lng,
                )
                await c.execute(
                    "INSERT INTO audit_logs(user_id,action,entity,house_id,details) "
                    "VALUES($1,$2,$3,$4,$5)",
                    int(ctx.user_id), "house.create", hid, hid,
                    json.dumps(body.model_dump()),
                )
    except Exception:
        # Release the claim so a retry is not locked out by a failed attempt.
        if rkey:
            await r.delete(rkey)
        raise
    created = {"house_id": hid, **body.model_dump()}
    if rkey:
        await r.set(rkey, json.dumps(created), ex=IDEMPOTENCY_TTL_SECONDS)
    return created
