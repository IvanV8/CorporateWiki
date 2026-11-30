import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException

from app.api.routes import router
from app.clients.services import S3ObjectStore, ServiceClients
from app.config import get_settings
from app.domain.errors import Problem
from app.domain.pipeline import Pipeline
from app.events.worker import EventWorker

log = structlog.get_logger()

def create_app(settings=None, *, sessions=None, clients=None, store=None, redis=None):
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, structlog.processors.TimeStamper(fmt='iso'), structlog.processors.JSONRenderer()])

    @asynccontextmanager
    async def lifespan(app):
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        app.state.engine = engine
        app.state.sessions = sessions or async_sessionmaker(engine, expire_on_commit=False)
        app.state.redis = redis or Redis.from_url(settings.redis_url)
        app.state.clients = clients or ServiceClients(settings)
        app.state.store = store or S3ObjectStore(settings)
        worker, task = None, None
        try:
            if settings.events_enabled:
                worker = EventWorker(settings, app.state.sessions, app.state.clients, app.state.redis)
                await worker.start()
                pipeline = Pipeline(settings, app.state.sessions, engine, app.state.clients, app.state.store, app.state.redis)
                task = asyncio.create_task(pipeline.loop())
            app.state.worker, app.state.pipeline_task = worker, task
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if worker:
                await worker.stop()
            if not clients:
                await app.state.clients.http.aclose()
            if not redis:
                await app.state.redis.aclose()
            await engine.dispose()

    app = FastAPI(title='Ingest Service API', version='1.0.0', lifespan=lifespan)
    app.state.settings = settings
    app.include_router(router)

    @app.middleware('http')
    async def trace(request, call_next):
        request.state.trace_id = request.headers.get('X-Trace-Id') or str(uuid4())
        structlog.contextvars.bind_contextvars(trace_id=request.state.trace_id)
        try:
            response = await call_next(request)
            response.headers['X-Trace-Id'] = request.state.trace_id
            log.info('request_completed', method=request.method, path=request.url.path, status=response.status_code)
            return response
        finally:
            structlog.contextvars.clear_contextvars()

    def problem(request, status, code, detail=''):
        return JSONResponse(status_code=status, media_type='application/problem+json', content={
            'type': 'https://errors.internal/' + code.lower(), 'title': code, 'status': status, 'code': code,
            'detail': detail, 'trace_id': getattr(request.state, 'trace_id', '')})

    @app.exception_handler(Problem)
    async def domain_error(request, exc):
        return problem(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return problem(request, 422, 'VALIDATION_ERROR', 'Invalid request parameters or body')

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return problem(request, exc.status_code, 'HTTP_' + str(exc.status_code))

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        log.exception('unhandled_error', trace_id=getattr(request.state, 'trace_id', ''))
        return problem(request, 500, 'INTERNAL_ERROR')

    @app.get('/healthz', operation_id='ingest.healthz')
    async def healthz():
        return {'status': 'ok'}

    @app.get('/readyz', operation_id='ingest.readyz')
    async def readyz(request: Request):
        try:
            async with app.state.sessions() as session:
                await session.execute(text('SELECT 1'))
            await app.state.redis.ping()
            if settings.events_enabled:
                worker = app.state.worker
                if not worker or not worker.nc.is_connected or app.state.pipeline_task.done() or any(t.done() for t in worker.tasks):
                    raise RuntimeError('Workers unavailable')
        except Exception as exc:
            raise Problem(503, 'NOT_READY') from exc
        return {'status': 'ready'}

    @app.get('/metrics', include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), headers={'Content-Type': CONTENT_TYPE_LATEST})

    return app

app = create_app()
