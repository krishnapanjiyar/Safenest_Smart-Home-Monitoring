from fastapi import APIRouter, Depends, HTTPException
from ..db import pg_pool
from ..tenant import context, Ctx

router = APIRouter()

@router.get("/audit-logs")
async def list_audit(
    ctx: Ctx = Depends(context),
    user_id: int | None = None,
    action: str | None = None,
    page: int = 1,
    size: int = 50,
):
    if ctx.role != "staff":
        raise HTTPException(403, "staff only")
    size = min(size, 200)
    pool = await pg_pool()
    async with pool.acquire() as c:
        q = ("SELECT log_id,user_id,action,entity,house_id,created_at "
             "FROM audit_logs ")
        conds, args = [], []
        if user_id:
            conds.append(f"user_id=${len(args)+1}")
            args.append(user_id)
        if action:
            conds.append(f"action=${len(args)+1}")
            args.append(action)
        if conds:
            q += "WHERE " + " AND ".join(conds) + " "
        q += (f"ORDER BY created_at DESC "
              f"LIMIT ${len(args)+1} OFFSET ${len(args)+2}")
        args.extend([size, (page - 1) * size])
        rows = await c.fetch(q, *args)
    return {"items": [dict(r) for r in rows]}
