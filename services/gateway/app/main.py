import asyncio
import logging
import ssl
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import structlog
import yaml
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.exceptions import HTTPException

from app.api.auth import router
from app.clients.access import Access
from app.clients.oidc import OIDC
from app.clients.proxy import clean_headers, proxy, tracing
from app.config import get_settings
from app.errors import GatewayError, UpstreamProblem, problem
from app.state import State

CONTRACT = yaml.safe_load(Path(__file__).with_name('public-api.yaml').read_text(encoding='utf-8-sig'))
ROUTES = sorted(CONTRACT['x-routes'], key=lambda r: len(r['prefix']), reverse=True)
MUTATING = {'POST', 'PUT', 'PATCH', 'DELETE'}
log = structlog.get_logger()


def route_for(path):
    return next((r for r in ROUTES if path == r['prefix'] or path.startswith(r['prefix'] + '/')), None)


def error_response(request, exc):
    trace_id = getattr(request.state, 'trace_id', '')
    if isinstance(exc, GatewayError):
        return problem(exc.status, exc.code, trace_id, exc.headers)
    if isinstance(exc, UpstreamProblem):
        headers = clean_headers(exc.response.headers)
        headers.pop('content-encoding', None)
        headers.pop('content-length', None)
        return Response(exc.response.content, status_code=exc.response.status_code,
                        headers=headers)
    if isinstance(exc, RedisError):
        return problem(503, 'SESSION_STORE_UNAVAILABLE', trace_id, {'Retry-After': '3'})
    if isinstance(exc, httpx.HTTPError):
        return problem(503, 'UPSTREAM_UNAVAILABLE', trace_id,
                       {'Retry-After': str(request.app.state.settings.upstream_retry_after)})
    if isinstance(exc, RequestValidationError):
        return problem(422, 'VALIDATION_ERROR', trace_id)
    if isinstance(exc, HTTPException):
        return problem(exc.status_code, {404: 'NOT_FOUND', 405: 'METHOD_NOT_ALLOWED'}.get(
            exc.status_code, 'HTTP_ERROR'), trace_id)
    log.exception('unhandled_error', trace_id=trace_id)
    return problem(500, 'INTERNAL_ERROR', trace_id)


class Boundary:
    """Pure ASGI middleware preserves streaming and disconnect cancellation."""
    def __init__(self, app, runtime):
        self.app, self.runtime = app, runtime

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        request.state.request_id = request.headers.get('x-request-id') or str(uuid.uuid4())
        parent = request.headers.get('traceparent', '').split('-')
        request.state.trace_id = parent[1] if len(parent) == 4 else uuid.uuid4().hex
        started, status = time.monotonic(), 500
        origin = request.headers.get('origin')
        allowed_origin = origin is not None and origin in self.runtime.settings.allowed_origins

        async def traced_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                message['headers'] = [(k, v) for k, v in message.get('headers', [])
                                      if k.lower() != b'x-request-id'
                                      and not k.lower().startswith(b'access-control-')]
                message['headers'].append((b'x-request-id', request.state.request_id.encode('latin-1')))
                # Responses vary by Origin, including errors and denied origins.
                message['headers'].append((b'vary', b'Origin'))
                if allowed_origin:
                    message['headers'].extend([
                        (b'access-control-allow-origin', origin.encode('latin-1')),
                        (b'access-control-allow-credentials', b'true'),
                    ])
                    if request.method == 'OPTIONS' and status == 204:
                        message['headers'].extend([
                            (b'access-control-allow-methods', b'GET, POST, PUT, PATCH, DELETE, OPTIONS'),
                            (b'access-control-allow-headers', b'Content-Type, Idempotency-Key, X-Request-Id'),
                            (b'access-control-max-age', b'600'),
                        ])
            await send(message)

        route = route_for(scope['path'])
        label = route['prefix'] if route else 'unmatched'
        try:
            path = scope['path']
            # Path rejection precedes authentication, CSRF, rate limits and all upstream traffic.
            if path == '/internal' or path.startswith('/internal/'):
                raise GatewayError(404, 'NOT_FOUND')
            if '\\' in path or any(segment in {'.', '..'} for segment in path.split('/')):
                raise GatewayError(404, 'NOT_FOUND')
            if path not in {'/healthz', '/readyz', '/metrics', '/openapi.json'}:
                if not route or route['auth'] == 'deny':
                    raise GatewayError(404, 'NOT_FOUND')
                if route['upstream'] in {'gateway', 'access'} and path not in CONTRACT['paths']:
                    raise GatewayError(404, 'NOT_FOUND')
            # Known paths accept preflight before method, CSRF, session and rate-limit checks.
            if request.method == 'OPTIONS':
                if not allowed_origin:
                    raise GatewayError(403, 'CORS_ORIGIN_DENIED')
                return await Response(status_code=204)(scope, receive, traced_send)
            if path not in {'/healthz', '/readyz', '/metrics', '/openapi.json'}:
                if 'methods' in route and request.method not in route['methods']:
                    raise GatewayError(405, 'METHOD_NOT_ALLOWED')
                request.state.route = route
                if (request.method in MUTATING
                        and request.headers.get('origin') not in self.runtime.settings.allowed_origins):
                    raise GatewayError(403, 'CSRF_ORIGIN_MISMATCH')
                session = None
                if route['auth'] == 'user':
                    session = await self.runtime.store.session(request)
                    request.state.session = session
                await self.runtime.store.limit(route, request, session['sub'] if session else '')
            await self.app(scope, receive, traced_send)
        except (GatewayError, UpstreamProblem, RedisError, httpx.HTTPError) as exc:
            await error_response(request, exc)(scope, receive, traced_send)
        finally:
            self.runtime.requests.labels(request.method, label, str(status)).inc()
            self.runtime.latency.labels(label).observe(time.monotonic() - started)
            log.info('http_request', method=request.method, route=label, status=status,
                     trace_id=request.state.trace_id, request_id=request.state.request_id)


def create_app(settings=None, redis=None, http=None):
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(processors=[structlog.processors.TimeStamper(fmt='iso'),
                                    structlog.processors.JSONRenderer()])
    if settings.env != 'dev' and not settings.oidc_enabled:
        raise ValueError('Production requires OIDC_ENABLED=true')
    if settings.env != 'dev' and not settings.act_keys:
        raise ValueError('Production requires ACT_KEYS')

    @asynccontextmanager
    async def lifespan(app):
        context = ssl.create_default_context(cafile=settings.internal_ca)
        if settings.access_client_cert:
            context.load_cert_chain(settings.access_client_cert, settings.access_client_key)
        app.state.http = http or httpx.AsyncClient(verify=context, timeout=5, follow_redirects=False,
                                                  trust_env=False)
        app.state.redis = redis or Redis.from_url(settings.redis_url, decode_responses=True,
                                                  socket_connect_timeout=1, socket_timeout=1)
        app.state.store = State(app.state.redis, settings)
        app.state.access = Access(app.state.http, app.state.store, settings)
        app.state.oidc = OIDC(app.state.http, app.state.store, settings)
        try:
            yield
        finally:
            if http is None:
                await app.state.http.aclose()
            if redis is None:
                await app.state.redis.aclose()

    app = FastAPI(title='Public API Gateway', version='1.0.0', lifespan=lifespan,
                  docs_url=None, redoc_url=None, redirect_slashes=False)
    app.state.settings = settings
    app.state.registry = CollectorRegistry()
    app.state.requests = Counter('gateway_requests_total', 'HTTP requests', ['method', 'route', 'status'],
                                 registry=app.state.registry)
    app.state.latency = Histogram('gateway_request_seconds', 'HTTP duration', ['route'],
                                  registry=app.state.registry)
    app.add_middleware(Boundary, runtime=app.state)
    for exception in (GatewayError, UpstreamProblem, RedisError, httpx.HTTPError,
                      HTTPException, RequestValidationError, Exception):
        async def handle(request, exc):
            return error_response(request, exc)
        app.add_exception_handler(exception, handle)
    app.include_router(router)

    @app.get('/healthz', operation_id='gateway.healthz')
    async def healthz():
        return {'status': 'ok'}

    @app.get('/readyz', operation_id='gateway.readyz')
    async def readyz():
        await app.state.redis.ping()
        async def check(name):
            response = await app.state.http.get(getattr(settings, name + '_url').rstrip('/') + '/readyz',
                                                timeout=1)
            if response.status_code != 200:
                raise GatewayError(503, 'UPSTREAM_UNAVAILABLE', {'Retry-After': '3'})
        await asyncio.gather(*(check(name) for name in ('access', 'documents', 'chat', 'ingest', 'audit')))
        return {'status': 'ready'}

    @app.get('/metrics', include_in_schema=False)
    async def metrics():
        return Response(generate_latest(app.state.registry), headers={'Content-Type': CONTENT_TYPE_LATEST})

    @app.api_route('/{path:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'],
                   include_in_schema=False)
    async def forward(request: Request, path: str):
        if request.url.path in {'/healthz', '/readyz', '/metrics'}:
            raise GatewayError(405, 'METHOD_NOT_ALLOWED')
        route = request.state.route
        if route['upstream'] in {'gateway', 'access', 'none'}:
            raise GatewayError(404, 'NOT_FOUND')
        token, claims = await app.state.access.act(request.state.session, tracing(request))
        policy = route.get('roles', {})
        required = policy.get('all', policy.get('write' if request.method in MUTATING else 'read', []))
        if required and not set(required).intersection(claims['roles']):
            raise GatewayError(403, 'FORBIDDEN')
        if request.method in MUTATING:
            await app.state.access.require_available(tracing(request))
        return await proxy(request, route, token)

    # The published document remains the canonical public API, including x-routes.
    app.openapi = lambda: CONTRACT
    return app


app = create_app()
