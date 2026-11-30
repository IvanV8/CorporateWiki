import asyncio
import time

import jwt
from redis.exceptions import RedisError

from app.errors import GatewayError, UpstreamProblem


class Access:
    def __init__(self, http, state, settings):
        self.http, self.state, self.settings = http, state, settings
        self.locks = [asyncio.Lock() for _ in range(64)]

    async def require_available(self, headers):
        # A cached decision must not authorize a mutation during an access outage.
        response = await self.http.get(self.settings.access_url.rstrip('/') + '/readyz',
                                       headers=headers, timeout=1.0)
        if response.status_code != 200:
            raise GatewayError(503, 'UPSTREAM_UNAVAILABLE', {'Retry-After': '3'})

    def claims(self, token, sub):
        try:
            header = jwt.get_unverified_header(token)
            key = self.settings.act_keys[header['kid']]
            claims = jwt.decode(token, key, algorithms=['EdDSA'], audience='consultant-internal',
                                options={'require': ['sub', 'exp', 'roles', 'spaces']})
            if claims['sub'] != sub:
                raise ValueError('subject mismatch')
            return claims
        except (jwt.PyJWTError, KeyError, ValueError, TypeError) as exc:
            raise GatewayError(503, 'INVALID_ACT_TOKEN', {'Retry-After': '3'}) from exc

    async def act(self, session, headers):
        async with self.locks[hash(session['sub']) % len(self.locks)]:
            return await self._act(session, headers)

    async def _act(self, session, headers):
        sub = session['sub']
        try:
            cached = await self.state.get(f'act:{sub}')
        except RedisError:
            cached = None
        if cached:
            return cached['token'], self.claims(cached['token'], sub)
        headers = {**headers, 'Accept-Encoding': 'identity'}
        if self.settings.auth_dev_mode:
            headers['X-Dev-Gateway'] = 'gateway'
        response = await self.http.post(
            self.settings.access_url.rstrip('/') + '/v1/tokens:act',
            json={'subject': sub, 'aud': 'consultant-internal',
                  'session_id': session['session_id'], 'ttl_seconds': 60},
            headers=headers, timeout=1.0,
        )
        if response.is_error:
            if response.headers.get('content-type', '').startswith('application/problem+json'):
                raise UpstreamProblem(response)
            raise GatewayError(503, 'UPSTREAM_UNAVAILABLE', {'Retry-After': '3'})
        try:
            token = response.json()['token']
        except (ValueError, KeyError, TypeError) as exc:
            raise GatewayError(502, 'INVALID_UPSTREAM_RESPONSE') from exc
        claims = self.claims(token, sub)
        ttl = min(45, int(claims['exp'] - time.time()) - 1)
        if ttl > 0:
            try:
                await self.state.put(f'act:{sub}', {'token': token}, ttl)
            except RedisError:
                pass
        return token, claims
