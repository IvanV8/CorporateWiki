import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.clients.object_store import S3ObjectStore
from app.config import get_settings
from app.db.session import session_factory
from app.domain.cache import TTLCache
from app.domain.errors import Problem
from app.events.worker import EventWorker

log = structlog.get_logger()
REQUESTS = Counter("documents_http_requests_total", "HTTP requests", ["method", "route", "status"])


def create_app(settings=None, object_store=None, sessions=None):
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
    async def lifespan(app):
        engine = None
        worker = None
        try:
            if sessions is None:
                engine, app.state.sessions = session_factory(settings.database_url)
            else:
                app.state.sessions = sessions
            app.state.object_store = object_store or S3ObjectStore(settings)
            await app.state.object_store.ensure_bucket()
            if settings.events_enabled:
                worker = EventWorker(settings, app.state.sessions)
                app.state.worker = worker
                await worker.start()
            yield
        finally:
            if worker:
                await worker.stop()
            if engine:
                await engine.dispose()

    app = FastAPI(title="Documents Service API", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.related_cache = TTLCache()
    app.state.reference_cache = TTLCache(capacity=2048)
    app.include_router(router)

    def problem_response(request, status, code, detail="", **extra):
        return JSONResponse(
            status_code=status,
            media_type="application/problem+json",
            content={
                "type": f"https://errors.internal/{code.lower()}",
                "title": code.replace("_", " ").title(),
                "status": status,
                "code": code,
                "trace_id": getattr(request.state, "trace_id", ""),
                **({"detail": detail} if detail else {}),
                **extra,
            },
        )

    @app.middleware("http")
    async def observe(request: Request, call_next):
        # Do not accept unbounded or control-character-containing values into log fields.
        trace_id = request.headers.get("X-Trace-Id", str(uuid4()))
        if len(trace_id) > 128 or not all(character.isprintable() for character in trace_id):
            trace_id = str(uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id)
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled_request_error")
            response = problem_response(request, 500, "INTERNAL_ERROR")
        route = getattr(request.scope.get("route"), "path", "unmatched")
        REQUESTS.labels(request.method, route, str(response.status_code)).inc()
        log.info("http_request", method=request.method, route=route, status=response.status_code)
        response.headers["X-Trace-Id"] = trace_id
        return response

    @app.exception_handler(Problem)
    async def domain_error(request, exc):
        return problem_response(request, exc.status, exc.code, exc.detail, **exc.extra)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]),
                "message": item["msg"],
                "code": item["type"],
            }
            for item in exc.errors()
        ]
        return problem_response(request, 422, "VALIDATION_ERROR", errors=errors)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return problem_response(request, exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail))

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, exc):
        log.warning("database_conflict")
        return problem_response(request, 409, "RESOURCE_CONFLICT")

    @app.get("/healthz", operation_id="documents.healthz", response_class=PlainTextResponse)
    async def healthz():
        return "ok"

    @app.get("/readyz", operation_id="documents.readyz")
    async def readyz(request: Request):
        try:
            async with asyncio.timeout(5):
                async with app.state.sessions() as session:
                    await session.execute(text("SELECT 1 FROM alembic_version LIMIT 1"))
                await app.state.object_store.check_ready()
                if settings.events_enabled:
                    worker = app.state.worker
                    if not worker.nc.is_connected or any(task.done() for task in worker.tasks):
                        raise RuntimeError("Event worker unavailable")
            return Response(status_code=200)
        except Exception:
            return problem_response(request, 503, "NOT_READY")

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app


app = create_app()
