from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import text
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.config import Settings, get_settings
from app.db.session import session_factory
from app.domain.errors import DatasetError
from app.events.worker import OutboxRelay

log = structlog.get_logger()
REQUESTS = Counter("dataset_http_requests_total", "HTTP requests", ["method", "route", "status"])
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")


def problem_response(request: Request, status: int, code: str, detail: str = "") -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": f"https://errors.internal/{code.lower()}",
            "title": code.replace("_", " ").title(),
            "status": status,
            "code": code,
            "detail": detail,
            "trace_id": request.state.trace_id,
        },
    )


def create_app(settings: Settings | None = None, sessions=None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.add_log_level,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = None
        relay = None
        if sessions is None:
            engine, app.state.sessions = session_factory(settings.database_url)
        try:
            if settings.events_enabled:
                relay = OutboxRelay(settings, app.state.sessions)
                relay.start()
            yield
        finally:
            if relay is not None:
                await relay.stop()
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Dataset Service", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions

    @app.middleware("http")
    async def observe(request: Request, call_next):
        trace = request.headers.get("traceparent", "")
        match = TRACEPARENT.match(trace)
        request.state.trace_id = match.group(1) if match else uuid4().hex
        request_id = request.headers.get("X-Request-Id") or str(uuid4())
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except DatasetError as exc:
            response = problem_response(request, exc.status, exc.code, exc.detail)
        REQUESTS.labels(request.method, request.url.path, response.status_code).inc()
        response.headers["X-Request-Id"] = request_id
        response.headers["X-Trace-Id"] = request.state.trace_id
        return response

    @app.exception_handler(DatasetError)
    async def dataset_error(request: Request, exc: DatasetError):
        return problem_response(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()
        )
        return problem_response(request, 422, "VALIDATION_ERROR", detail)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return problem_response(request, exc.status_code, "HTTP_ERROR", str(exc.detail))

    app.include_router(router)

    @app.get("/healthz", operation_id="dataset.healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", operation_id="dataset.readyz")
    async def readyz(request: Request):
        try:
            async with request.app.state.sessions() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            return problem_response(request, 503, "NOT_READY", "Database is unavailable")
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
