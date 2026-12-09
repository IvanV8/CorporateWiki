import asyncio
import logging
import re
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import select
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.api.worker import router as worker_router
from app.clients.dataset import DatasetClient, DatasetReader
from app.config import Settings, get_settings
from app.db.models import Job
from app.db.session import session_factory
from app.domain.errors import Problem
from app.domain.trainer import Trainer
from app.events.worker import OutboxWorker

log = structlog.get_logger()
REQUESTS = Counter("training_http_requests_total", "HTTP requests", ["method", "route", "status"])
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


def create_app(settings: Settings | None = None, sessions=None, dataset: DatasetReader | None = None):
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
    async def lifespan(app: FastAPI):
        state = app.state
        engine = None
        tasks = []
        if sessions is None:
            engine, state.sessions = session_factory(settings.database_url)
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
                state.dataset = dataset if dataset is not None else DatasetClient(http, settings.dataset_url)
                state.trainer_task = None
                if settings.trainer_mode == "mock":
                    trainer = Trainer(
                        state.sessions, step_interval=settings.training_step_interval,
                        gpu_memory_gb=settings.gpu_memory_gb,
                    )
                    state.trainer_task = asyncio.create_task(trainer.run(), name="training-trainer")
                    tasks.append(state.trainer_task)
                state.outbox = None
                state.outbox_task = None
                if settings.events_enabled:
                    state.outbox = OutboxWorker(settings, state.sessions)
                    state.outbox_task = asyncio.create_task(state.outbox.run(), name="training-outbox")
                    tasks.append(state.outbox_task)
                try:
                    yield
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Training Service", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.dataset = dataset
    app.include_router(router)
    app.include_router(worker_router)

    @app.middleware("http")
    async def observe(request: Request, call_next):
        traceparent = request.headers.get("traceparent", "")
        match = TRACEPARENT.fullmatch(traceparent)
        if match and (match[1] == "0" * 32 or match[2] == "0" * 16):
            match = None
        trace_id = request.headers.get("X-Trace-Id", "")
        if not trace_id or len(trace_id) > 128 or not trace_id.isprintable():
            trace_id = match[1] if match else uuid4().hex
        request.state.trace_id = trace_id
        request.state.traceparent = traceparent if match else None
        with structlog.contextvars.bound_contextvars(trace_id=trace_id):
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
    async def domain_error(request: Request, exc: Problem):
        return problem_response(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return problem_response(request, 422, "VALIDATION_ERROR")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return problem_response(request, exc.status_code, f"HTTP_{exc.status_code}")

    @app.get("/healthz", operation_id="training.healthz", response_class=PlainTextResponse)
    async def healthz():
        return "ok"

    @app.get("/readyz", operation_id="training.readyz", responses={503: {"description": "Не готов"}})
    async def readyz(request: Request):
        state = app.state
        try:
            async with asyncio.timeout(3):
                async with state.sessions() as db:
                    await db.execute(select(Job.id).limit(1))
                if settings.trainer_mode == "mock" and state.trainer_task.done():
                    raise RuntimeError("Trainer is unavailable")
                if settings.events_enabled and (state.outbox_task.done() or not state.outbox.ready):
                    raise RuntimeError("Outbox relay is unavailable")
        except Exception:
            return problem_response(request, 503, "NOT_READY")
        return Response(status_code=200)

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app


app = create_app()
