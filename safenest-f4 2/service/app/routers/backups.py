import os
import uuid
import subprocess
from datetime import datetime
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from ..db import r
from ..tenant import context, Ctx

router = APIRouter()

class BackupReq(BaseModel):
    target: str  # 'postgres' or 'mongo'

class RestoreReq(BaseModel):
    target: str
    point_in_time: str | None = None

async def _run_backup(job_id: str, target: str) -> None:
    await r.hset(
        f"job:{job_id}",
        mapping={"status": "running", "target": target,
                 "started_at": datetime.utcnow().isoformat()},
    )
    ts = datetime.utcnow().strftime("%Y%m%dT%H%M%S")
    path = f"/tmp/{target}_{ts}.dump"
    try:
        if target == "postgres":
            subprocess.run(
                ["pg_dump", "-h", "postgres", "-U", "safenest",
                 "-d", "safenest", "-Fc", "-f", path],
                env={**os.environ, "PGPASSWORD": "safenest"},
                check=True,
            )
        elif target == "mongo":
            subprocess.run(
                ["mongodump", "--host", "mongo", "--out", path],
                check=True,
            )
        else:
            raise ValueError("bad target")
        size = os.path.getsize(path) if os.path.isfile(path) else 0
        await r.hset(
            f"job:{job_id}",
            mapping={"status": "done", "path": path, "size": str(size),
                     "finished_at": datetime.utcnow().isoformat()},
        )
    except Exception as e:
        await r.hset(
            f"job:{job_id}",
            mapping={"status": "failed", "error": str(e)[:200]},
        )

@router.post("/db/backups", status_code=202)
async def start_backup(
    body: BackupReq, bg: BackgroundTasks, ctx: Ctx = Depends(context)
):
    if ctx.role != "staff":
        raise HTTPException(403, "staff only")
    if body.target not in ("postgres", "mongo"):
        raise HTTPException(400, "bad target")
    job_id = f"J-{uuid.uuid4().hex[:6].upper()}"
    await r.hset(
        f"job:{job_id}",
        mapping={"status": "queued", "target": body.target},
    )
    bg.add_task(_run_backup, job_id, body.target)
    return {"job_id": job_id, "status": "queued"}

@router.get("/db/backups")
async def list_backups(ctx: Ctx = Depends(context)):
    if ctx.role != "staff":
        raise HTTPException(403, "staff only")
    out = []
    async for k in r.scan_iter("job:*"):
        rec = await r.hgetall(k)
        rec["job_id"] = k.split(":")[1]
        out.append(rec)
    out.sort(key=lambda j: j.get("started_at", ""), reverse=True)
    return {"items": out}

@router.post("/db/restore", status_code=202)
async def restore(body: RestoreReq, ctx: Ctx = Depends(context)):
    """Demo endpoint: real PITR flow is described in ARCHITECTURE.md."""
    if ctx.role != "staff":
        raise HTTPException(403, "staff only")
    job_id = f"R-{uuid.uuid4().hex[:6].upper()}"
    await r.hset(
        f"job:{job_id}",
        mapping={
            "status": "simulated",
            "target": body.target,
            "point_in_time": body.point_in_time or "latest",
            "note": "Demo-only: real pg_basebackup+WAL replay in production.",
        },
    )
    return {"job_id": job_id, "status": "accepted"}
