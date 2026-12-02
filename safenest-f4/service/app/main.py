from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from .routers import houses, alerts, events, audit, backups, health

app = FastAPI(
    title="SafeNest Data Management (F4)",
    version="1.0.0",
    description="Krishna Panjiyar · CMPE 281 · Group I · Deliverable #3",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

for r in (houses, alerts, events, audit, backups, health):
    app.include_router(r.router, prefix="/api/v1")

@app.get("/")
def root():
    return {"service": "safenest-data", "component": "F4", "status": "up"}
