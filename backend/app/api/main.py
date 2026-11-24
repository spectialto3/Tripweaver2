"""FastAPI application entrypoint."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

from ..config import get_settings, print_config, validate_config
from ..db.database import init_db
from .routes import auth, trips_v2
from ..persistence.models import Base
from ..persistence.repository import Conflict, NotFound
from ..db.database import engine
from fastapi.responses import JSONResponse

settings = get_settings()


class _UvicornAccessNoiseFilter(logging.Filter):
    """Drop very noisy local health/root probes from uvicorn access logs."""

    _ignored_fragments = (
        '"GET / HTTP/',
        '"GET /health HTTP/',
    )

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not any(fragment in message for fragment in self._ignored_fragments)


def _install_access_log_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if any(isinstance(item, _UvicornAccessNoiseFilter) for item in access_logger.filters):
        return
    access_logger.addFilter(_UvicornAccessNoiseFilter())

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Personal travel planning, research, evidence and itinerary validation.",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Planning is the only active product surface. Retired feature modules are not
# imported, so their service dependencies cannot affect core startup.
for router in (auth.router, trips_v2.router):
    app.include_router(router, prefix="/api")


@app.post("/api/trip/plan", status_code=410, include_in_schema=False)
def retired_planner():
    return JSONResponse(status_code=410, content={"detail": "旧规划入口已停用，请使用 /api/v2/trips"})


Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")


@app.middleware("http")
async def force_utf8_json_charset(request: Request, call_next) -> Response:
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("application/json") and "charset=" not in content_type.lower():
        response.headers["content-type"] = f"{content_type}; charset=utf-8"
    return response


@app.middleware("http")
async def log_api_json_response(request: Request, call_next) -> Response:
    # Never buffer SSE or log response bodies (login responses contain JWTs).
    response = await call_next(request)
    logging.getLogger(__name__).info("%s %s status=%s", request.method, request.url.path, response.status_code)
    return response


@app.exception_handler(NotFound)
async def not_found_handler(request: Request, exc: NotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(Conflict)
async def conflict_handler(request: Request, exc: Conflict):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.on_event("startup")
async def startup_event() -> None:
    print("\n" + "=" * 60)
    print(f"Starting {settings.app_name} v{settings.app_version}")
    print("=" * 60)

    _install_access_log_filter()
    logging.getLogger(__name__).info("Database backend=%s; legacy_planner=%s", engine.dialect.name, settings.enable_legacy_planner)
    if engine.dialect.name == "sqlite":
        # Local compatibility only. Production schema is managed by Alembic.
        init_db()
        Base.metadata.create_all(engine)
        from ..persistence.session_schema import session_metadata
        session_metadata().create_all(engine)
    else:
        from sqlalchemy import inspect
        if not inspect(engine).has_table("task_runs"):
            raise RuntimeError("Database schema missing: run alembic upgrade head")

    print("\nAPI docs: http://localhost:8000/docs")
    print("ReDoc: http://localhost:8000/redoc")
    print("=" * 60 + "\n")


@app.on_event("shutdown")
async def shutdown_event() -> None:
    engine.dispose()
    print("\n" + "=" * 60)
    print("Shutting down application...")
    print("=" * 60 + "\n")


@app.get("/")
async def root() -> dict:
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "running",
        "docs": "/docs",
        "redoc": "/redoc",
    }


@app.get("/health")
async def health() -> dict:
    return {
        "status": "healthy",
        "service": settings.app_name,
        "version": settings.app_version,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.api.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
    )
