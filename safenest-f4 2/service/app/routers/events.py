from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError
from ..db import mdb
from ..tenant import context, Ctx

router = APIRouter()

mdb["sensor_events"].create_index("event_id", unique=True)
mdb["sensor_events"].create_index([("house_id", 1), ("ts", -1)])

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
    doc = body.dict() | {"ts": datetime.utcnow()}
    try:
        mdb["sensor_events"].insert_one(doc)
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
    docs = list(
        mdb["sensor_events"]
        .find(q, {"_id": 0})
        .sort("ts", -1)
        .limit(min(limit, 200))
    )
    for d in docs:
        if isinstance(d.get("ts"), datetime):
            d["ts"] = d["ts"].isoformat()
    return {"items": docs}
