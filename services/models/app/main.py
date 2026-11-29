import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal

import anyio
import httpx
import structlog
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from redis.asyncio import Redis
from starlette.exceptions import HTTPException

from app.api.auth import Principal, authenticate, require_admin
from app.api.schemas import ChatRequest, EmbeddingsRequest, RerankRequest
from app.clients.provider import HTTPProvider
from app.config import Settings
from app.domain.errors import GatewayError
from app.domain.gateway import Gateway
from app.domain.registry import Registry
from app.domain.storage import Storage
from app.events.usage import Usage

logger = structlog.get_logger()


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "models_requests_total", "HTTP requests", ["method", "route", "status"], registry=self.registry
        )
        self.duration = Histogram(
            "models_request_duration_seconds", "Request duration", ["route"], registry=self.registry
        )
        self.tokens = Counter(
            "models_tokens_total", "Model token usage", ["model", "kind"], registry=self.registry
        )
        self.cache_hits = Counter(
            "models_embedding_cache_hits_total", "Embedding cache hits", registry=self.registry
        )
        self.degraded = Gauge(
            "degraded_mode", "Dependency degradation", ["dependency"], registry=self.registry
        )
        self.dlq = Counter(
            "models_usage_dlq_total", "Usage batches exhausted retries", registry=self.registry
        )


class RequestContext:
    def __init__(self, app, metrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        trace_id = headers.get(b"x-trace-id", b"").decode("latin1")[:128] or str(uuid.uuid4())
        scope.setdefault("state", {})["trace_id"] = trace_id
        started = time.monotonic()
        status = 500

        async def traced_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append((b"x-trace-id", trace_id.encode("latin1")))
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        finally:
            route = getattr(scope.get("route"), "path", "unmatched")
            duration = time.monotonic() - started
            self.metrics.requests.labels(scope["method"], route, str(status)).inc()
            self.metrics.duration.labels(route).observe(duration)
            logger.info(
                "request_completed",
                trace_id=trace_id,
                route=route,
                status=status,
                duration_ms=int(duration * 1000),
            )


class OwnedStream(StreamingResponse):
    def __init__(self, body, upstream):
        super().__init__(
            body,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self.upstream = upstream

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Shield cleanup from Starlette's disconnect cancellation scope.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()
                await self.upstream.aclose()


async def until_disconnect(request: Request, operation):
    """Cancel inference even when the client leaves before response headers."""

    async def disconnected():
        while True:
            if (await request.receive())["type"] == "http.disconnect":
                return

    worker = asyncio.create_task(operation)
    watcher = asyncio.create_task(disconnected())
    transferred = False
    try:
        done, _ = await asyncio.wait({worker, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if watcher in done:
            raise asyncio.CancelledError
        result = worker.result()
        transferred = True
        return result
    except asyncio.CancelledError:
        logger.info("inference_cancelled", trace_id=request.state.trace_id, cancelled=True)
        raise
    finally:
        watcher.cancel()
        if not worker.done():
            worker.cancel()
        with anyio.CancelScope(shield=True):
            results = await asyncio.gather(worker, watcher, return_exceptions=True)
            # A disconnect can race with successful first-token prefetch.
            if not transferred and isinstance(results[0], tuple):
                body, upstream = results[0]
                await body.aclose()
                await upstream.aclose()


def problem(request: Request, status: int, code: str, detail: str, retry_after=None):
    body = {
        "type": f"urn:problem:{code.lower()}",
        "title": code.replace("_", " ").title(),
        "status": status,
        "code": code,
        "detail": detail,
        "trace_id": getattr(request.state, "trace_id", ""),
    }
    headers = {}
    if retry_after is not None:
        body["retry_after"] = retry_after
        headers["Retry-After"] = str(retry_after)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(body, status_code=status, media_type="application/problem+json", headers=headers)


def create_app(settings: Settings | None = None, *, http_client=None, redis_client=None):
    settings = settings or Settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(
        processors=[structlog.processors.TimeStamper(fmt="iso"), structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, settings.log_level.upper())),
    )
    metrics = Metrics()
    client = (
        http_client
        if http_client is not None
        else httpx.AsyncClient(
            timeout=httpx.Timeout(settings.ttft_seconds, connect=5),
            follow_redirects=False,
            trust_env=False,
        )
    )
    redis = (
        redis_client
        if redis_client is not None
        else Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=0.3,
            socket_timeout=0.3,
            decode_responses=True,
        )
    )
    storage = Storage(redis, settings, metrics.degraded)
    provider = HTTPProvider(client)
    registry = Registry(settings, provider, storage)
    usage = Usage(settings, redis, metrics)
    gateway = Gateway(settings, provider, registry, storage, usage, metrics)

    @asynccontextmanager
    async def lifespan(app):
        usage.task = asyncio.create_task(usage.run())
        try:
            yield
        finally:
            await usage.close()
            if http_client is None:
                await client.aclose()
            if redis_client is None:
                await redis.aclose()

    app = FastAPI(title="Models Gateway API", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.gateway = gateway
    app.state.usage = usage
    app.state.registry = registry
    app.add_middleware(RequestContext, metrics=metrics)

    @app.exception_handler(GatewayError)
    async def gateway_error(request, exc):
        return problem(request, exc.status, exc.code, exc.detail, exc.retry_after)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return problem(request, 422, "VALIDATION_ERROR", "Request does not match the API schema")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE"}
        return problem(request, exc.status_code, codes.get(exc.status_code, "HTTP_ERROR"), str(exc.detail))

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        logger.exception("unhandled_error", trace_id=getattr(request.state, "trace_id", ""))
        return problem(request, 500, "INTERNAL_ERROR", "Internal error")

    @app.get("/healthz", operation_id="models.healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", operation_id="models.readyz")
    async def readyz():
        await registry.ready()
        return {"status": "ready"}

    @app.get("/metrics")
    async def prometheus():
        return Response(
            generate_latest(metrics.registry), media_type="text/plain; version=0.0.4; charset=utf-8"
        )

    @app.get("/v1/models", operation_id="models.listModels")
    async def models(principal: Annotated[Principal, Depends(authenticate)]):
        return await registry.listing()

    @app.post("/v1/chat/completions", operation_id="models.chatCompletions")
    async def chat(
        payload: ChatRequest,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        x_timeout_ms: Annotated[int | None, Header(ge=100, le=300000)] = None,
    ):
        await storage.quota(principal.user)
        if payload.user and payload.user != principal.user:
            raise GatewayError(403, "FORBIDDEN", "Usage identity must match the act token subject")
        if payload.stream:
            body, upstream = await until_disconnect(
                request, gateway.open_stream(payload, principal.user, request.state.trace_id, x_timeout_ms)
            )
            return OwnedStream(body, upstream)
        return await until_disconnect(
            request, gateway.chat(payload, principal.user, request.state.trace_id, x_timeout_ms)
        )

    @app.post("/v1/embeddings", operation_id="models.createEmbeddings")
    async def embeddings(
        payload: EmbeddingsRequest, request: Request, principal: Annotated[Principal, Depends(authenticate)]
    ):
        await storage.quota(principal.user)
        if len(await request.body()) > 256 * 1024:
            raise GatewayError(413, "PAYLOAD_TOO_LARGE", "Embedding request exceeds 256 KiB")
        return await until_disconnect(
            request, gateway.embeddings(payload, principal.user, request.state.trace_id)
        )

    @app.post("/v1/rerank", operation_id="models.rerank")
    async def rerank(
        payload: RerankRequest, request: Request, principal: Annotated[Principal, Depends(authenticate)]
    ):
        await storage.quota(principal.user)
        return await until_disconnect(
            request, gateway.rerank(payload, principal.user, request.state.trace_id)
        )

    @app.get("/v1/usage", operation_id="models.getUsage")
    async def get_usage(
        principal: Annotated[Principal, Depends(authenticate)],
        start: Annotated[datetime | None, Query(alias="from")] = None,
        end: Annotated[datetime | None, Query(alias="to")] = None,
        group_by: Literal["model", "user", "day"] = "day",
    ):
        require_admin(principal)
        if (start and start.tzinfo is None) or (end and end.tzinfo is None):
            raise GatewayError(422, "VALIDATION_ERROR", "Usage timestamps require a timezone")
        if start and end and start > end:
            raise GatewayError(422, "VALIDATION_ERROR", "from must not be later than to")
        return usage.query(group_by, start, end)

    return app


app = create_app()
