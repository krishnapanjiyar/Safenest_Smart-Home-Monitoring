import json
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from ..db import pg_pool
from ..tenant import context, set_tenant, Ctx

router = APIRouter()

class ApplyEvent(BaseModel):
    event_id: str
    house_id: str
    device_id: str | None = None
    event_type: str
    severity: str
    confidence: float
    clip_ref: str | None = None

@router.post("/alert-events/apply", status_code=201)
async def apply_event(body: ApplyEvent, ctx: Ctx = Depends(context)):
    """P24 — atomic idempotent alert creation or merge."""
    if not ctx.allows(body.house_id):
        raise HTTPException(403, "forbidden")

    pool = await pg_pool()
    async with pool.acquire() as c:
        async with c.transaction():
            await set_tenant(c, ctx)

            prior = await c.fetchrow(
                "SELECT alert_id, result FROM alert_event_receipts "
                "WHERE event_id=$1",
                body.event_id,
            )
            if prior:
                return {
                    "alert_id": prior["alert_id"],
                    "result": json.loads(prior["result"]),
                    "duplicate": True,
                }

            merge = await c.fetchrow(
                "SELECT alert_id FROM alerts "
                "WHERE house_id=$1 AND event_type=$2 "
                "AND status IN ('new','notified','acknowledged') "
                "AND created_at > now() - interval '10 minutes' "
                "ORDER BY created_at DESC LIMIT 1",
                body.house_id, body.event_type,
            )
            if merge:
                aid = merge["alert_id"]
                await c.execute(
                    "UPDATE alerts SET count=count+1, version=version+1 "
                    "WHERE alert_id=$1",
                    aid,
                )
                result = {"merged": True}
            else:
                aid = f"A-{uuid.uuid4().hex[:6].upper()}"
                await c.execute(
                    "INSERT INTO alerts(alert_id,house_id,device_id,"
                    "event_type,severity,confidence,clip_ref) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7)",
                    aid, body.house_id, body.device_id, body.event_type,
                    body.severity, body.confidence, body.clip_ref,
                )
                result = {"merged": False}

            await c.execute(
                "INSERT INTO alert_event_receipts("
                "event_id,house_id,alert_id,result) VALUES($1,$2,$3,$4)",
                body.event_id, body.house_id, aid, json.dumps(result),
            )
            await c.execute(
                "INSERT INTO audit_logs(user_id,action,entity,house_id,details) "
                "VALUES($1,$2,$3,$4,$5)",
                int(ctx.user_id), "alert.apply", aid, body.house_id,
                json.dumps(body.dict()),
            )
    return {"alert_id": aid, "result": result, "duplicate": False}

@router.get("/alerts")
async def list_alerts(
    ctx: Ctx = Depends(context),
    house_id: str | None = None,
    page: int = 1,
    size: int = 50,
):
    size = min(size, 200)
    pool = await pg_pool()
    async with pool.acquire() as c:
        async with c.transaction():
            await set_tenant(c, ctx)
            if house_id:
                if not ctx.allows(house_id):
                    raise HTTPException(403, "forbidden")
                rows = await c.fetch(
                    "SELECT alert_id,house_id,event_type,severity,status,"
                    "count,created_at FROM alerts WHERE house_id=$1 "
                    "ORDER BY created_at DESC LIMIT $2 OFFSET $3",
                    house_id, size, (page - 1) * size,
                )
            else:
                rows = await c.fetch(
                    "SELECT alert_id,house_id,event_type,severity,status,"
                    "count,created_at FROM alerts "
                    "ORDER BY created_at DESC LIMIT $1 OFFSET $2",
                    size, (page - 1) * size,
                )
    return {"items": [dict(r) for r in rows]}
