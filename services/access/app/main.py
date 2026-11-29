import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.config import Settings, get_settings
from app.db.session import database
from app.domain.cache import MemoryScopeCache, RedisScopeCache
from app.domain.errors import AccessError
from app.domain.tokens import Tokens
from app.events.relay import consumer_loop, relay_loop

REQUESTS = Counter("access_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("access_http_request_seconds", "HTTP latency", ["method", "route"])
log = structlog.get_logger()


def problem(request, status, code, detail):
    return JSONResponse(status_code=status, media_type="application/problem+json", content={
        "type": f"https://errors.internal/{code.lower()}", "title": code.replace("_", " ").title(),
        "status": status, "code": code, "detail": detail,
        "trace_id": getattr(request.state, "trace_id", ""),
    })


def create_app(settings: Settings | None = None):
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ])
    engine, sessions = database(settings)
    cache = (
        MemoryScopeCache() if settings.scope_cache_backend == "memory"
        else RedisScopeCache(settings.redis_url)
    )

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        if settings.relay_enabled:
            tasks = [asyncio.create_task(relay_loop(settings, sessions)),
                     asyncio.create_task(consumer_loop(settings, sessions))]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await cache.close()
            await engine.dispose()

    app = FastAPI(title="Access Service API", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.engine = engine
    app.state.cache = cache
    app.state.tokens = Tokens(settings)

    @app.middleware("http")
    async def observe(request: Request, call_next):
        import time
        started = time.monotonic()
        request.state.trace_id = str(uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=request.state.trace_id)
        response = await call_next(request)
        route = getattr(request.scope.get("route"), "path", "unmatched")
        REQUESTS.labels(request.method, route, response.status_code).inc()
        LATENCY.labels(request.method, route).observe(time.monotonic() - started)
        response.headers["X-Trace-Id"] = request.state.trace_id
        log.info("request_completed", method=request.method, route=route, status=response.status_code)
        return response

    @app.exception_handler(AccessError)
    async def access_error(request, exc):
        return problem(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return problem(request, 422, "VALIDATION_ERROR", "Request does not match the contract")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return problem(request, exc.status_code, code, "Request could not be handled")

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, exc):
        return problem(request, 409, "CONFLICT", "Resource conflicts with existing data")

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        log.warning("database_unavailable", error=type(exc).__name__)
        return problem(request, 503, "DATABASE_UNAVAILABLE", "Access database unavailable")

    @app.exception_handler(OSError)
    @app.exception_handler(TimeoutError)
    async def connection_error(request, exc):
        return problem(request, 503, "DATABASE_UNAVAILABLE", "Access database unavailable")

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        log.error("internal_error", error=type(exc).__name__)
        return problem(request, 500, "INTERNAL_ERROR", "Internal error")

    @app.get("/healthz", operation_id="access.healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", operation_id="access.readyz")
    async def readyz():
        async with app.state.sessions() as session:
            state = await session.scalar(text("SELECT version FROM policy_state WHERE id = 1"))
            if state is None:
                raise AccessError(503, "DATABASE_UNAVAILABLE", "Policy state is not initialized")
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    app.include_router(router)
    return app


app = create_app()
