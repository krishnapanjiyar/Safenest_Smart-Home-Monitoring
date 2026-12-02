from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from ..db import pg_pool, mdb, r
from ..tenant import context, Ctx

router = APIRouter()

@router.get("/health")
async def health():
    deps = {}
    try:
        pool = await pg_pool()
        async with pool.acquire() as c:
            await c.fetchval("SELECT 1")
        deps["postgres"] = "up"
    except Exception:
        deps["postgres"] = "down"
    try:
        await run_in_threadpool(mdb.command, "ping")
        deps["mongo"] = "up"
    except Exception:
        deps["mongo"] = "down"
    try:
        await r.ping()
        deps["redis"] = "up"
    except Exception:
        deps["redis"] = "down"
    status = "ok" if all(v == "up" for v in deps.values()) else "degraded"
    return {"status": status, "deps": deps}

@router.get("/db/health")
async def db_health(ctx: Ctx = Depends(context)):
    if ctx.role != "staff":
        raise HTTPException(403, "staff only")
    pool = await pg_pool()
    async with pool.acquire() as c:
        conns = await c.fetchval("SELECT count(*) FROM pg_stat_activity")
        size = await c.fetchval("SELECT pg_database_size('safenest')")
        tables = await c.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='public'"
        )
    stats = await run_in_threadpool(mdb.command, "dbStats")
    return {
        "postgres": {
            "connections": conns,
            "size_bytes": size,
            "tables": tables,
            "slow_queries": [],
        },
        "mongo": {
            "storage_bytes": stats.get("storageSize", 0),
            "collections": stats.get("collections", 0),
            "objects": stats.get("objects", 0),
        },
        "status": "healthy",
    }
