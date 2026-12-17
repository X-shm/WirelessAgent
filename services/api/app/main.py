"""WirelessAgent 閳?FastAPI application entry point."""
import os
import sys
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.limiter import limiter
from app.services.monitoring import measure_request, monitor, probe_database
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler
from app.database import engine
from app.models.base import Base
from app.routes import auth, chat, session, file, library, analytics, papers, projects, tasks, workspace
from app.middleware.auth import auth_middleware
from app.services.protocol_chat import warm_protocol_retriever
from app.services.protocol_run import maintain_protocol_runs, stop_protocol_workers

# The digest service is deployed separately; it is absent from a fresh checkout.
_DIGEST_SCRIPTS = os.path.join(settings.arxiv_digest_dir, "scripts")
if os.path.isfile(os.path.join(_DIGEST_SCRIPTS, "digest_routes.py")):
    os.environ.setdefault("ARXIV_DIGEST_DIR", settings.arxiv_digest_dir)
    if _DIGEST_SCRIPTS not in sys.path:
        sys.path.insert(0, _DIGEST_SCRIPTS)
    from digest_routes import router as digest_router
else:
    digest_router = None


def _ensure_columns(conn):
    """Only add nullable columns. Refuse to start with an incompatible schema."""
    from sqlalchemy import inspect, text

    inspector = inspect(conn)
    guard = "IF NOT EXISTS " if conn.dialect.name == "postgresql" else ""
    for table, column, datatype in (
        ("messages", "tool_calls", "JSON"),
        ("sessions", "mode", "VARCHAR(8)"),
    ):
        if column not in {c["name"] for c in inspector.get_columns(table)}:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {guard}{column} {datatype}"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_columns)
    sampler = asyncio.create_task(monitor.run())
    maintenance = asyncio.create_task(maintain_protocol_runs())
    warmup = asyncio.create_task(warm_protocol_retriever())
    try:
        yield
    finally:
        for task in (sampler, warmup, maintenance):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await stop_protocol_workers()
        await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Auth middleware (must be before CORS to process auth headers)
app.middleware("http")(auth_middleware)
app.middleware("http")(measure_request)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(session.router)
app.include_router(file.router)
app.include_router(library.router)
app.include_router(analytics.router)
app.include_router(papers.router)
app.include_router(projects.router)
app.include_router(tasks.router)
app.include_router(workspace.router)
if digest_router is not None:
    app.include_router(digest_router, prefix="/api/digest")


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": settings.app_name}

@app.get("/api/health/ready")
async def ready():
    try:
        await asyncio.wait_for(probe_database(), timeout=3)
    except Exception:
        return JSONResponse({"ready": False}, status_code=503, headers={"Cache-Control": "no-store"})
    return JSONResponse({"ready": True}, headers={"Cache-Control": "no-store"})


@app.get("/library", include_in_schema=False)
async def library_page():
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "library.html"))



# 鈹€鈹€ Serve built frontend (production) 鈹€鈹€
_FRONTEND_DIST = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "dist")
if os.path.isdir(_FRONTEND_DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(_FRONTEND_DIST, "assets")), name="static")
    @app.get("/{path:path}")
    async def spa_fallback(path: str):
        if path.startswith("api/"):
            from fastapi import HTTPException
            raise HTTPException(status_code=404)
        index = os.path.join(_FRONTEND_DIST, "index.html")
        if os.path.exists(index):
            return FileResponse(index)
        return {"detail": "Frontend not built"}

