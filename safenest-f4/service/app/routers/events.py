from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError
from ..db import mdb
from ..tenant import context, Ctx

router = APIRouter()

_indexes_ready = False

async def ensure_indexes() -> None:
    """Create Mongo indexes on first use.

    Doing this at import time made the module unimportable whenever Mongo was
    not already reachable, which broke `pytest` collection.
    """
    global _indexes_ready
    if _indexes_ready:
        return
    def _build():
        mdb["sensor_events"].create_index("event_id", unique=True)
        mdb["sensor_events"].create_index([("house_id", 1), ("ts", -1)])
    await run_in_threadpool(_build)
    _indexes_ready = True

class EventIn(BaseModel):
    event_id: str
    house_id: str
    device_id: str
    label: str
    confidence: float
    clip_ref: str | None = None

@router.post("/events", status_code=201)
async def ingest(body: EventIn, ctx: Ctx = Depends(context)):
    if not ctx.allows(body.house_id):
        raise HTTPException(403, "forbidden")
    await ensure_indexes()
    doc = body.model_dump() | {"ts": datetime.utcnow()}
    try:
        # PyMongo is synchronous; off-loading keeps it off the event loop.
        await run_in_threadpool(mdb["sensor_events"].insert_one, doc)
        return {"stored": True, "event_id": body.event_id}
    except DuplicateKeyError:
        return {
            "stored": False,
            "event_id": body.event_id,
            "duplicate": True,
        }

@router.get("/events")
async def query(
    ctx: Ctx = Depends(context),
    house_id: str | None = None,
    label: str | None = None,
    limit: int = 50,
):
    q: dict = {}
    if ctx.role != "staff":
        q["house_id"] = {"$in": ctx.house_ids}
    if house_id:
        if ctx.role != "staff" and house_id not in ctx.house_ids:
            raise HTTPException(403, "forbidden")
        q["house_id"] = house_id
    if label:
        q["label"] = label
    await ensure_indexes()
    def _find():
        return list(
            mdb["sensor_events"]
            .find(q, {"_id": 0})
            .sort("ts", -1)
            .limit(min(limit, 200))
        )
    docs = await run_in_threadpool(_find)
    for d in docs:
        if isinstance(d.get("ts"), datetime):
            d["ts"] = d["ts"].isoformat()
    return {"items": docs}
