import json
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from app.clients.proxy import tracing
from app.errors import GatewayError
from app.state import COOKIE, REFRESH_COOKIE

router = APIRouter()
STATE_COOKIE = '__Host-dsh_oauth'


class Login(BaseModel):
    username: str
    password: str


@router.get('/v1/auth/oidc/authorize', operation_id='gateway.oidcAuthorize')
async def authorize(request: Request, return_to: str = '/'):
    if not request.app.state.settings.oidc_enabled:
        raise GatewayError(404, 'NOT_FOUND')
    location, state = await request.app.state.oidc.authorize(return_to)
    response = RedirectResponse(location, status_code=302)
    response.set_cookie(STATE_COOKIE, state, max_age=600, secure=True,
                        httponly=True, samesite='lax', path='/')
    return response


@router.get('/v1/auth/callback', operation_id='gateway.oidcCallback')
async def callback(request: Request, code: str, state: str):
    runtime = request.app.state
    if not runtime.settings.oidc_enabled:
        raise GatewayError(404, 'NOT_FOUND')
    if not secrets.compare_digest(request.cookies.get(STATE_COOKIE, ''), state):
        raise GatewayError(401, 'INVALID_OAUTH_STATE')
    raw = await runtime.store.redis.getdel(f'oauth_state:{state}')
    if not raw:
        raise GatewayError(401, 'INVALID_OAUTH_STATE')
    saved = json.loads(raw)
    tokens = await runtime.oidc.exchange({'grant_type': 'authorization_code', 'code': code,
                                         'code_verifier': saved['verifier'],
                                         'redirect_uri': runtime.settings.oidc_redirect_uri})
    data = await runtime.oidc.identity(tokens, nonce=saved['nonce'])
    response = RedirectResponse(saved['return_to'], status_code=302)
    await runtime.store.create(data, response)
    response.delete_cookie(STATE_COOKIE, secure=True, httponly=True, samesite='lax')
    return response


@router.post('/v1/auth/login', operation_id='gateway.localLogin')
async def login(request: Request, credentials: Login):
    runtime = request.app.state
    if runtime.settings.oidc_enabled or runtime.settings.env != 'dev':
        raise GatewayError(404, 'NOT_FOUND')
    user = None
    for entry in runtime.settings.dev_users.split(';'):
        parts = entry.split(':', 2)
        if len(parts) != 3:
            continue
        username, password, roles = parts
        if (secrets.compare_digest(username.encode(), credentials.username.encode())
                and secrets.compare_digest(password.encode(), credentials.password.encode())):
            user = {'id': username, 'email': username if '@' in username else f'{username}@dev.local',
                    'display_name': username, 'roles': roles.split(','), 'spaces': []}
    if user is None:
        raise GatewayError(401, 'UNAUTHENTICATED')
    response = JSONResponse(user)
    await runtime.store.create({'sub': user['id'], 'profile': user, 'tokens': {}}, response)
    return response


@router.post('/v1/auth/refresh', operation_id='gateway.refresh', status_code=204)
async def refresh(request: Request):
    runtime = request.app.state
    rid = request.cookies.get(REFRESH_COOKIE)
    raw = await runtime.store.redis.getdel(f'refresh:{rid}') if rid else None
    if not raw:
        raise GatewayError(401, 'UNAUTHENTICATED')
    data = json.loads(raw)
    # Revoke the old session before any network call: refresh is single-use even on failure.
    await runtime.store.revoke(data)
    if runtime.settings.oidc_enabled:
        refresh_token = data.get('tokens', {}).get('refresh_token')
        if not refresh_token:
            raise GatewayError(401, 'UNAUTHENTICATED')
        tokens = await runtime.oidc.exchange({'grant_type': 'refresh_token', 'refresh_token': refresh_token})
        identity = (await runtime.oidc.identity(tokens, expected_sub=data['sub'])
                    if 'id_token' in tokens else {**data, 'tokens': tokens})
        # Providers may omit a replacement refresh token.
        identity['tokens'].setdefault('refresh_token', refresh_token)
        data = identity
    response = Response(status_code=204)
    await runtime.store.create(data, response)
    return response


@router.post('/v1/auth/logout', operation_id='gateway.logout', status_code=204)
async def logout(request: Request):
    store = request.app.state.store
    data = await store.session(request)
    await store.revoke(data)
    response = Response(status_code=204)
    for name in (COOKIE, REFRESH_COOKIE):
        response.delete_cookie(name, path='/', secure=True, httponly=True, samesite='lax')
    return response


@router.get('/v1/me', operation_id='gateway.me')
async def me(request: Request):
    from app.clients.proxy import proxy
    token, _ = await request.app.state.access.act(request.state.session, tracing(request))
    return await proxy(request, request.state.route, token)
