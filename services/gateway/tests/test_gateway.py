import asyncio
import time
from contextlib import asynccontextmanager

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fakeredis.aioredis import FakeRedis
from jsonschema import validate
from redis.exceptions import ConnectionError

from app.config import Settings
from app.main import CONTRACT, ROUTES, create_app
from app.state import COOKIE, REFRESH_COOKIE

ORIGIN = 'https://consultant.corp.local'


@asynccontextmanager
async def gateway(role='admin', unavailable=False, auth_dev_mode=False):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.PEM,
                                               serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    settings = Settings(dev_users=f'user:password:{role}', act_keys={'test': public},
                        allowed_origins=[ORIGIN], auth_dev_mode=auth_dev_mode)
    redis = FakeRedis(decode_responses=True)
    calls = []

    async def upstream(request):
        calls.append(request)
        if unavailable:
            raise httpx.ConnectError('offline', request=request)
        if request.url.path == '/v1/tokens:act':
            token = jwt.encode({'sub': 'user', 'roles': [role], 'spaces': ['s1'],
                                'aud': 'consultant-internal', 'exp': int(time.time()) + 60},
                               private, algorithm='EdDSA', headers={'kid': 'test'})
            return httpx.Response(200, json={'token': token, 'token_type': 'Bearer', 'expires_in': 60,
                                            'scope': {'subject': 'user', 'roles': [role], 'spaces': ['s1'],
                                                      'expires_at': '2099-01-01T00:00:00Z'}})
        if request.url.path == '/v1/me':
            return httpx.Response(200, json={'id': 'user', 'email': 'user@dev.local',
                                            'roles': [role], 'spaces': ['s1']})
        return httpx.Response(200, json={'items': []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_http:
        app = create_app(settings, redis=redis, http=upstream_http)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                              headers={'Origin': ORIGIN}) as client,
        ):
            yield app, client, calls
    await redis.aclose()


async def login(client):
    response = await client.post('/v1/auth/login', json={'username': 'user', 'password': 'password'})
    assert response.status_code == 200
    return response


@pytest.mark.asyncio
async def test_login_schema_cookie_and_server_side_session():
    async with gateway() as (app, client, _):
        response = await login(client)
        validate(response.json(), CONTRACT['components']['schemas']['MeResponse'])
        cookie = response.headers.get_list('set-cookie')[0]
        assert 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=lax' in cookie
        sid = client.cookies.get(COOKIE)
        stored = await app.state.store.get(f'session:{sid}')
        assert stored['sub'] == 'user'
        assert 0 < await app.state.redis.ttl(f'session:{sid}') <= 28800
        assert '.' not in sid


@pytest.mark.asyncio
async def test_unauthenticated_and_disabled_dev_header():
    async with gateway() as (_, client, calls):
        response = await client.get('/v1/documents', headers={'X-Dev-User': 'user:admin:s1'})
        assert response.status_code == 401
        assert response.headers['content-type'].startswith('application/problem+json')
        assert response.json()['code'] == 'UNAUTHENTICATED'
        validate(response.json(), CONTRACT['components']['schemas']['Problem'])
        assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/internal', '/internal/v1/anything', '/unknown', '/v1/auth/missing'])
async def test_unknown_and_internal_never_reach_upstream(path):
    async with gateway() as (_, client, calls):
        for method in ('GET', 'POST'):
            response = await client.request(method, path, headers={'Origin': 'https://evil.local'})
            assert response.status_code == 404
        assert not calls


@pytest.mark.asyncio
async def test_role_denied_before_documents_request():
    async with gateway('viewer') as (_, client, calls):
        await login(client)
        response = await client.post('/v1/documents', json={})
        assert response.status_code == 403
        assert response.json()['code'] == 'FORBIDDEN'
        assert all(r.url.path == '/v1/tokens:act' for r in calls)


@pytest.mark.asyncio
async def test_act_cache_tracing_and_untrusted_headers():
    async with gateway() as (_, client, calls):
        await login(client)
        parent = '00-' + 'a' * 32 + '-' + 'b' * 16 + '-01'
        for _ in range(10):
            response = await client.get('/v1/documents?limit=1', headers={
                'traceparent': parent, 'X-Act-Token': 'attacker', 'Authorization': 'Bearer attacker'})
            assert response.status_code == 200
            assert response.headers['x-request-id']
        assert sum(r.url.path == '/v1/tokens:act' for r in calls) == 1
        document_call = calls[-1]
        assert document_call.headers['traceparent'] == parent
        assert document_call.headers['x-act-token'] != 'attacker'
        assert 'cookie' not in document_call.headers
        assert 'authorization' not in document_call.headers


@pytest.mark.asyncio
@pytest.mark.parametrize('auth_dev_mode', [True, False])
async def test_act_dev_gateway_header(auth_dev_mode):
    async with gateway(auth_dev_mode=auth_dev_mode) as (_, client, calls):
        await login(client)
        response = await client.get('/v1/me', headers={'X-Dev-Gateway': 'attacker'})
        assert response.status_code == 200
        act_calls = [r for r in calls if r.url.path == '/v1/tokens:act']
        assert len(act_calls) == 1
        if auth_dev_mode:
            assert act_calls[0].headers['X-Dev-Gateway'] == 'gateway'
        else:
            assert 'X-Dev-Gateway' not in act_calls[0].headers


@pytest.mark.asyncio
async def test_refresh_rotates_and_logout_revokes():
    async with gateway() as (app, client, _):
        await login(client)
        old_sid, old_refresh = client.cookies.get(COOKIE), client.cookies.get(REFRESH_COOKIE)
        assert (await client.post('/v1/auth/refresh')).status_code == 204
        assert client.cookies.get(COOKIE) != old_sid
        assert await app.state.redis.get(f'session:{old_sid}') is None
        assert await app.state.redis.get(f'refresh:{old_refresh}') is None
        assert (await client.post('/v1/auth/logout')).status_code == 204
        assert (await client.get('/v1/me')).status_code == 401


@pytest.mark.asyncio
async def test_csrf_and_validation():
    async with gateway() as (_, client, calls):
        response = await client.post('/v1/auth/login', headers={'Origin': 'https://evil.local'}, json={})
        assert response.status_code == 403
        assert response.json()['code'] == 'CSRF_ORIGIN_MISMATCH'
        assert (await client.post('/v1/auth/login', json={})).status_code == 422
        assert not calls


@pytest.mark.asyncio
async def test_upstream_unavailable_keeps_liveness():
    async with gateway(unavailable=True) as (_, client, _):
        await login(client)
        response = await client.get('/v1/documents')
        assert response.status_code == 503
        assert response.json()['code'] == 'UPSTREAM_UNAVAILABLE'
        assert response.headers['retry-after']
        assert (await client.get('/healthz')).status_code == 200


@pytest.mark.asyncio
async def test_redis_bucket_and_local_fallback():
    async with gateway() as (app, _client, _):
        from starlette.requests import Request
        request = Request({'type': 'http', 'client': ('127.0.0.1', 123), 'headers': []})
        route = {'prefix': '/test', 'rate_limit': {'rps': 0.001, 'burst': 2, 'per': 'ip'}}
        await app.state.store.limit(route, request)
        await app.state.store.limit(route, request)
        from app.errors import GatewayError
        with pytest.raises(GatewayError) as caught:
            await app.state.store.limit(route, request)
        assert caught.value.status == 429
        class Offline:
            async def eval(self, *args):
                raise ConnectionError('offline')
        app.state.store.redis = Offline()
        await app.state.store.limit(route, request)
        with pytest.raises(GatewayError):
            await app.state.store.limit(route, request)


def test_operation_ids_and_route_table():
    app = create_app(Settings())
    actual = {(r.path, method): r.operation_id for r in app.routes if hasattr(r, 'operation_id')
              for method in r.methods}
    for path, methods in CONTRACT['paths'].items():
        for method, operation in methods.items():
            assert actual[path, method.upper()] == operation['operationId']
    assert next(r for r in ROUTES if r['prefix'] == '/internal')['auth'] == 'deny'

@pytest.mark.asyncio
async def test_sse_yields_each_chunk_and_closes_on_consumer_cancel():
    from starlette.requests import Request

    from app.clients.proxy import proxy
    closed = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'event: delta\ndata: first\n\n'
            await asyncio.sleep(0)
            yield b'event: delta\ndata: second\n\n'
            await asyncio.Event().wait()

        async def aclose(self):
            closed.append(True)

    async def upstream(request):
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, stream=Stream())

    async with (
        gateway() as (app, _, _),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as streaming_http,
    ):
        app.state.http = streaming_http
        scope = {'type': 'http', 'method': 'GET', 'path': '/v1/sessions/s/events',
                 'raw_path': b'/v1/sessions/s/events', 'query_string': b'',
                 'headers': [], 'app': app, 'state': {'request_id': 'test', 'trace_id': 'test'}}
        async def receive():
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        request = Request(scope, receive)
        route = next(r for r in ROUTES if r['prefix'] == '/v1/sessions')
        response = await proxy(request, route, 'internal-token')
        assert response.headers['x-accel-buffering'] == 'no'
        assert response.headers['cache-control'] == 'no-cache, no-transform'
        assert await anext(response.body_iterator) == b'event: delta\ndata: first\n\n'
        assert await anext(response.body_iterator) == b'event: delta\ndata: second\n\n'
        await response.body_iterator.aclose()
        assert closed == [True]


@pytest.mark.asyncio
async def test_upstream_problem_is_preserved():
    from starlette.requests import Request

    from app.clients.proxy import proxy
    body = b'{"type":"https://errors.internal/missing","title":"Missing","status":404,"code":"DOC_MISSING"}'
    async def upstream(request):
        return httpx.Response(404, content=body, headers={'Content-Type': 'application/problem+json',
                                                       'Retry-After': '9'})
    async with (
        gateway() as (app, _, _),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_http,
    ):
        app.state.http = upstream_http
        scope = {'type': 'http', 'method': 'GET', 'path': '/v1/documents/missing',
                 'raw_path': b'/v1/documents/missing', 'query_string': b'', 'headers': [],
                 'app': app, 'state': {'request_id': 'test', 'trace_id': 'test'}}
        async def receive():
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        response = await proxy(Request(scope, receive),
                               next(r for r in ROUTES if r['prefix'] == '/v1/documents'), 'token')
        assert response.status_code == 404
        assert response.body == body
        assert response.headers['retry-after'] == '9'


def test_batch_resolve_action_path_has_its_own_route():
    from app.main import route_for

    route = route_for('/v1/documents:batchResolve')
    assert route['prefix'] == '/v1/documents:batchResolve'
    assert route['upstream'] == 'documents'
    assert 'POST' in route['methods']
    # batchResolve is a read: viewers must be allowed despite POST.
    assert 'viewer' in route['roles']['read']
    assert 'viewer' in route['roles']['write']


def test_batch_resolve_route_does_not_shadow_documents():
    from app.main import route_for

    assert route_for('/v1/documents')['prefix'] == '/v1/documents'
    assert route_for('/v1/documents/abc')['prefix'] == '/v1/documents'
