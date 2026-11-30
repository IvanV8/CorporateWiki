import asyncio
import logging
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from redis.asyncio import Redis
from sqlalchemy.exc import DBAPIError, IntegrityError
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.clients.models import ModelsClient
from app.config import get_settings
from app.db.repository import cleanup, execute
from app.db.session import session_factory
from app.domain.errors import Problem
from app.domain.search import SearchService
from app.events.worker import EventWorker

log = structlog.get_logger()
REQUESTS = Counter("retrieval_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("retrieval_http_duration_seconds", "HTTP latency", ["route"])


async def garbage_collect(app):
    while True:
        try:
            async with app.state.sessions() as session, session.begin():
                await cleanup(session)
        except Exception:
            log.exception("index_cleanup_failed")
        await asyncio.sleep(app.state.settings.cleanup_interval_seconds)


def create_app(settings=None, sessions=None, models=None, redis=None):
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ])

    @asynccontextmanager
    async def lifespan(app):
        engine, worker, task = None, None, None
        try:
            if sessions is None:
                engine, app.state.sessions = session_factory(settings.database_url)
            app.state.models = models if models is not None else ModelsClient(settings)
            app.state.redis = redis if redis is not None else Redis.from_url(
                settings.redis_url, socket_connect_timeout=0.05, socket_timeout=0.05
            )
            app.state.search = SearchService(
                app.state.sessions, app.state.models, app.state.redis, settings
            )
            if settings.events_enabled:
                worker = EventWorker(settings, app.state.sessions)
                app.state.worker = worker
                await worker.start()
            task = asyncio.create_task(garbage_collect(app))
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if worker:
                await worker.stop()
            if models is None and hasattr(app.state, "models"):
                await app.state.models.close()
            if redis is None and hasattr(app.state, "redis"):
                await app.state.redis.aclose()
            if engine:
                await engine.dispose()

    app = FastAPI(
        title="Retrieval Service API", version="1.0.0", lifespan=lifespan,
        docs_url=None, redoc_url=None,
    )
    app.state.settings = settings
    if sessions is not None:
        app.state.sessions = sessions
    if models is not None:
        app.state.models = models
    if redis is not None:
        app.state.redis = redis
    app.include_router(router)

    def problem_response(request, status, code, detail=""):
        return JSONResponse(
            status_code=status, media_type="application/problem+json",
            content={
                "type": f"https://errors.internal/{code.lower()}",
                "title": code.replace("_", " ").title(), "status": status, "code": code,
                "trace_id": getattr(request.state, "trace_id", ""),
                **({"detail": detail} if detail else {}),
            },
        )

    @app.middleware("http")
    async def observe(request: Request, call_next):
        request.state.started_at = perf_counter()
        trace_id = request.headers.get("X-Trace-Id", str(uuid4()))
        if len(trace_id) > 128 or not all(c.isprintable() for c in trace_id):
            trace_id = str(uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id)
        try:
            oversized = False
            if request.url.path.endswith("/chunks:batchUpsert"):
                parts, size = [], 0
                async for part in request.stream():
                    size += len(part)
                    if size > 8 * 1024 * 1024:
                        oversized = True
                        break
                    parts.append(part)
                if not oversized:
                    # Starlette's cached Request replays this body to the application.
                    request._body = b"".join(parts)
            response = (
                problem_response(request, 413, "PAYLOAD_TOO_LARGE")
                if oversized else await call_next(request)
            )
        except Exception:
            log.exception("unhandled_request_error")
            response = problem_response(request, 500, "INTERNAL_ERROR")
        route = getattr(request.scope.get("route"), "path", "unmatched")
        REQUESTS.labels(request.method, route, str(response.status_code)).inc()
        LATENCY.labels(route).observe(perf_counter()-request.state.started_at)
        log.info("http_request", method=request.method, route=route, status=response.status_code)
        response.headers["X-Trace-Id"] = trace_id
        return response

    @app.exception_handler(Problem)
    async def domain_error(request, exc):
        return problem_response(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return problem_response(request, 422, "VALIDATION_ERROR")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return problem_response(request, exc.status_code, f"HTTP_{exc.status_code}")

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return problem_response(request, 409, "RESOURCE_CONFLICT")

    @app.exception_handler(DBAPIError)
    async def unavailable(request, exc):
        log.exception("index_unavailable")
        return problem_response(request, 503, "INDEX_UNAVAILABLE")

    @app.get("/healthz", operation_id="retrieval.healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", operation_id="retrieval.readyz")
    async def readyz(request: Request):
        try:
            async with asyncio.timeout(2):
                async with app.state.sessions() as session:
                    await execute(session, "SELECT revision FROM index_state WHERE id=1")
                    await execute(session, "SELECT 1 FROM chunks LIMIT 1")
                if settings.events_enabled:
                    worker = app.state.worker
                    if not worker.nc.is_connected or any(t.done() for t in worker.tasks):
                        raise RuntimeError("Event worker unavailable")
            return Response(status_code=200)
        except Exception:
            return problem_response(request, 503, "NOT_READY")

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app


app = create_app()
