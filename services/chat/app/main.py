import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.clients.services import DocumentsClient, ModelsClient, RetrievalClient
from app.config import get_settings
from app.db.session import session_factory
from app.domain.errors import Problem
from app.events.worker import EventWorker

log = structlog.get_logger()
REQUESTS = Counter("chat_http_requests_total", "HTTP requests", ["method", "route", "status"])


def create_app(settings=None, sessions=None, retrieval=None, models=None, documents=None):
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
        engine, worker = None, None
        try:
            if sessions is None:
                engine, app.state.sessions = session_factory(settings.database_url)
            async with httpx.AsyncClient() as http:
                app.state.http = http
                app.state.retrieval = retrieval or RetrievalClient(http, settings.retrieval_url)
                app.state.models = models or ModelsClient(http, settings)
                app.state.documents = documents or DocumentsClient(http, settings.documents_url)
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

    app = FastAPI(title="Chat Service API", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.retrieval, app.state.models, app.state.documents = retrieval, models, documents
    app.include_router(router)

    def problem_response(request, status, code, detail=""):
        return JSONResponse(
            status_code=status,
            media_type="application/problem+json",
            content={
                "type": f"https://errors.internal/{code.lower()}",
                "title": code.replace("_", " ").title(),
                "status": status,
                "code": code,
                "detail": detail,
                "trace_id": getattr(request.state, "trace_id", ""),
            },
        )

    @app.middleware("http")
    async def observe(request: Request, call_next):
        trace_id = request.headers.get("X-Trace-Id", str(uuid4()))
        if len(trace_id) > 128 or not all(c.isprintable() for c in trace_id):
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

    @app.get("/healthz", operation_id="chat.healthz", response_class=PlainTextResponse)
    async def healthz():
        return "ok"

    @app.get("/readyz", operation_id="chat.readyz")
    async def readyz(request: Request):
        try:
            async with asyncio.timeout(5):
                async with app.state.sessions() as db:
                    await db.execute(text("SELECT 1 FROM alembic_version LIMIT 1"))
                if settings.events_enabled:
                    worker = app.state.worker
                    if not worker.nc.is_connected or any(task.done() for task in worker.tasks):
                        raise RuntimeError("Event worker unavailable")
                if hasattr(app.state, "http"):
                    responses = await asyncio.gather(
                        *[
                            app.state.http.get(url.rstrip("/") + "/readyz", timeout=2)
                            for url in (settings.retrieval_url, settings.models_url)
                        ]
                    )
                    for response in responses:
                        response.raise_for_status()
            return Response(status_code=200)
        except Exception:
            return problem_response(request, 503, "NOT_READY")

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app


app = create_app()
