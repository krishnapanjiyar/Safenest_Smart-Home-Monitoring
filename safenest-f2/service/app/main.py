"""F2 Home IoT Device Manager - cloud device service.

Run: uvicorn app.main:app --port 8002
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import errors
from .api import health_router, router
from .config import Settings
from .runtime import Runtime

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

UI_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "ui", "index.html")


def create_app(runtime: Runtime | None = None, settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.rt = runtime or Runtime(settings)
        await app.state.rt.start()
        yield
        await app.state.rt.stop()

    app = FastAPI(
        title="SafeNest Home IoT Device Manager (F2)",
        version="1.0.0",
        description="Charan Sai Gandham · CMPE 281 · Group I · Component 2. APIs V1-V15 of Table 28.",
        lifespan=lifespan,
    )
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    errors.install(app)
    app.include_router(router)
    app.include_router(health_router)

    @app.get("/", include_in_schema=False)
    async def index():
        ui = os.path.abspath(os.environ.get("F2_UI_FILE", UI_FILE))
        if os.path.exists(ui):
            return FileResponse(ui)
        return {"service": "safenest-devices", "component": "F2", "docs": "/docs"}

    return app


app = create_app()
