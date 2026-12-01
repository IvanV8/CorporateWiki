import logging
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException

from app.api.auth import Problem
from app.api.routes import router
from app.config import Settings
from app.domain.exports import ExportWorker
from app.events.retry import RetryStore
from app.events.worker import EventWorker

REQUESTS = Counter("audit_http_requests_total", "HTTP requests", ["method", "route", "status"])
DURATION = Histogram("audit_http_request_duration_seconds", "HTTP latency", ["method", "route"])
log = structlog.get_logger()


def create_app(settings=None):
    settings = settings or Settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )

    @asynccontextmanager
    async def lifespan(app):
        engine = create_async_engine(
            settings.database_url, pool_pre_ping=True, connect_args={"timeout": 3, "command_timeout": 15}
        )
        app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
        app.state.worker = EventWorker(settings, app.state.sessions, RetryStore(settings.retry_path))
        app.state.exports = ExportWorker(settings, app.state.sessions)
        try:
            await app.state.worker.start()
            app.state.exports.start()
            yield
        finally:
            await app.state.exports.stop()
            await app.state.worker.stop()
            await engine.dispose()

    app = FastAPI(title="Audit Service API", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(router)

    def response(request, status, code):
        return JSONResponse(
            status_code=status,
            media_type="application/problem+json",
            content={
                "type": f"https://errors.internal/{code.lower()}",
                "title": code.replace("_", " "),
                "status": status,
                "code": code,
                "trace_id": getattr(request.state, "trace_id", ""),
            },
        )

    @app.exception_handler(Problem)
    async def problem_handler(request, exc):
        return response(request, exc.status, exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        return response(request, 422, "VALIDATION_ERROR")

    @app.exception_handler(HTTPException)
    async def http_handler(request, exc):
        return response(
            request,
            exc.status_code,
            {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR"),
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_handler(request, exc):
        return response(request, 503, "STORAGE_UNAVAILABLE")

    @app.exception_handler(Exception)
    async def internal_handler(request, exc):
        log.error(
            "audit_internal_error",
            error=type(exc).__name__,
            trace_id=getattr(request.state, "trace_id", None),
        )
        return response(request, 500, "INTERNAL_ERROR")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        request.state.trace_id = request.headers.get("X-Trace-Id", str(uuid4()))[:128]
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=request.state.trace_id)
        start = perf_counter()
        status = 500
        try:
            result = await call_next(request)
            status = result.status_code
            result.headers["X-Trace-Id"] = request.state.trace_id
            return result
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            elapsed = perf_counter() - start
            REQUESTS.labels(request.method, route, str(status)).inc()
            DURATION.labels(request.method, route).observe(elapsed)
            log.info("audit_request", method=request.method, route=route, status=status, duration=elapsed)

    return app


app = create_app()
