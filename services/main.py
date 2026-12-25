"""Local composition root.

Every service package is mounted into one FastAPI process listening on
http://localhost:8114. There is no gateway and no deploy target — see
"Deployment — LOCAL ONLY" in claude.md.

Purpose:    build the one FastAPI app: start the background loops, set up CORS
            and metrics, translate domain errors to JSON, expose /health, and
            mount every service's routes.
Why needed: this is the entry point (`uvicorn services.main:app`). Without it
            nothing runs: no routes, no session timer, no Observer, no
            evaluation worker.
Contains:
    lifespan             - on startup launches the timer, Observer and evaluation
                           worker loops; on shutdown cancels them and releases
                           Redis and the database.
    app                  - the ASGI application (CORS + Prometheus /metrics).
    domain_error_handler - converts any `DomainError` to {"error": {...}} with
                           its HTTP status, so services never import HTTP.
    health               - `/health`: database and Redis status, never failing.
    include_router calls - mount auth, session, lobby, speech, metrics,
                           evaluation, notifications, realtime, simulation,
                           practice and the platform routers.
Used by:    tests/conftest and tests/test_realtime_ws (they import `app`);
            uvicorn and the launchers run it.
Depends on: ai_platform (bridge, deps), auth/lobby/metrics/notifications/
            practice/session/speech routers, evaluation (router, worker),
            observer/service, realtime (timer, ws), simulation, and
            common (config, db, errors, logging, redis_client).
"""

import asyncio  # create and cancel the background loops
import logging  # startup and health-check logs
from collections.abc import AsyncIterator  # lifespan return type
from contextlib import asynccontextmanager  # build the startup/shutdown lifespan

from fastapi import FastAPI, Request  # the app and request type for the error handler
from fastapi.middleware.cors import CORSMiddleware  # let the browser frontend call the API
from fastapi.responses import JSONResponse  # error responses
from prometheus_fastapi_instrumentator import Instrumentator  # exposes /metrics for Prometheus
from sqlalchemy import text  # raw SELECT 1 for the health check

from services.ai_platform.bridge import erase_router, require_signed_identity
from services.ai_platform.bridge import router as platform_router
from services.ai_platform.deps import router as platform_deps_router
from services.auth.router import router as auth_router
from services.briefs.router import router as briefs_router
from services.coaching.router import router as coaching_router
from services.common.config import settings
from services.common.db import engine
from services.common.errors import DomainError
from services.common.logging import configure_logging
from services.common.rate_limit import rate_limit
from services.common.redis_client import DISABLED as REDIS_DISABLED
from services.common.redis_client import close_redis, ping_redis
from services.evaluation.router import router as evaluation_router
from services.evaluation.worker import run_worker
from services.lobby.router import router as lobby_router
from services.metrics.router import router as metrics_router
from services.notifications.router import router as notifications_router
from services.observability.router import router as observability_router
from services.observer.service import run_observer_loop
from services.practice.router import router as practice_router
from services.privacy.retention import run_daily as run_retention
from services.privacy.router import router as privacy_router
from services.realtime.fanout import RedisFanout
from services.realtime.hub import hub
from services.realtime.timer import run_ticker
from services.realtime.ws import router as realtime_router
from services.session.router import router as session_router
from services.simulation import router as simulation_router
from services.speech.router import router as speech_router
from services.topics import router as topics_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the background loops on startup; stop them and release resources on shutdown."""
    # Startup: switch logging to JSON before anything else logs.
    configure_logging(settings.log_level)
    settings.require_real_secrets()
    require_signed_identity()
    logger.info(
        "backend starting",
        extra={"env": settings.app_env, "url": f"http://{settings.api_host}:{settings.api_port}"},
    )
    # The background loops run in-process: one instance of everything, no
    # scheduler and no separate worker service (claude.md "Deployment - LOCAL
    # ONLY"). None of them is on the request path, and each contains its own
    # failures, so a stalled loop degrades one capability rather than the app.
    # Deployed, the loops run in their own services (`python -m services.workers`)
    # and several API copies share rooms through Redis.
    background: list[asyncio.Task] = []
    if settings.run_background_loops:
        background += [
            asyncio.create_task(run_ticker(), name="session-timer"),
            asyncio.create_task(run_observer_loop(), name="observer-loop"),
            asyncio.create_task(run_worker(), name="evaluation-worker"),
            asyncio.create_task(run_retention(), name="audio-retention"),
        ]
    if settings.hub_fanout:
        hub.fanout = RedisFanout()
        background.append(asyncio.create_task(hub.fanout.run(hub), name="room-fanout"))
    try:
        # The app serves requests while we are suspended here.
        yield
    finally:
        # Shutdown: stop the loops first, then release shared connections.
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await close_redis()
        await engine.dispose()


# The ASGI app served by uvicorn (`services.main:app`).
app = FastAPI(
    title="GD Platform API",
    version="0.1.0",
    description="Group Discussion platform with agentic AI evaluation. Local development only.",
    lifespan=lifespan,
)

# Let the browser frontend (a different origin/port) call this API with cookies/tokens.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Prometheus scrapes /metrics (see infra/prometheus/prometheus.yml).
app.middleware("http")(rate_limit)
Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    """Translate any DomainError into {"error": {code, message}} with its HTTP status."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


@app.get("/health", tags=["ops"])
async def health() -> dict:
    """Liveness plus dependency status. Never fails the request when a
    dependency is down — the caller decides what to do with `degraded`."""
    checks: dict[str, bool | None] = {"database": False, "redis": False}
    # Database check: a trivial query proves the connection works.
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception as exc:
        logger.warning("database health check failed", extra={"error": str(exc)})

    # Switched off by configuration (no-Docker mode) is not a fault: every
    # caller already runs without it, so it does not make the service degraded.
    redis_off = settings.redis_url == REDIS_DISABLED
    checks["redis"] = None if redis_off else await ping_redis()

    # Overall status ignores checks that are intentionally off (None).
    return {
        "status": "ok" if all(v for v in checks.values() if v is not None) else "degraded",
        "env": settings.app_env,
        "checks": checks,
    }


# Mount every service's routes on the one app.
app.include_router(auth_router)
app.include_router(session_router)
app.include_router(lobby_router)
app.include_router(speech_router)
app.include_router(metrics_router)
app.include_router(evaluation_router)
app.include_router(notifications_router)
app.include_router(realtime_router)
app.include_router(simulation_router)
app.include_router(practice_router)
app.include_router(observability_router)
app.include_router(topics_router)
app.include_router(briefs_router)
app.include_router(coaching_router)
app.include_router(privacy_router)
app.include_router(platform_router)
app.include_router(erase_router)
app.include_router(platform_deps_router)
