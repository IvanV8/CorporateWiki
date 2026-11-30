import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode, urlsplit

import jwt

from app.errors import GatewayError


class OIDC:
    def __init__(self, http, state, settings):
        self.http, self.state, self.settings = http, state, settings
        self.cached = {}

    async def metadata(self):
        if self.cached.get('until', 0) > time.monotonic():
            return self.cached
        issuer = self.settings.oidc_issuer.rstrip('/')
        response = await self.http.get(issuer + '/.well-known/openid-configuration', timeout=5)
        response.raise_for_status()
        metadata = response.json()
        if metadata['issuer'].rstrip('/') != issuer:
            raise GatewayError(503, 'OIDC_CONFIGURATION_ERROR')
        keys = await self.http.get(metadata['jwks_uri'], timeout=5)
        keys.raise_for_status()
        self.cached = {**metadata, 'keys': keys.json()['keys'], 'until': time.monotonic() + 600}
        return self.cached

    async def authorize(self, return_to):
        if (not return_to.startswith('/') or return_to.startswith('//')
                or '\\' in return_to or any(ord(c) < 32 for c in return_to)
                or urlsplit(return_to).netloc):
            raise GatewayError(422, 'INVALID_RETURN_TO')
        metadata = await self.metadata()
        state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        await self.state.put(f'oauth_state:{state}',
                             {'verifier': verifier, 'nonce': nonce, 'return_to': return_to}, 600)
        query = urlencode({'response_type': 'code', 'client_id': self.settings.oidc_client_id,
                           'redirect_uri': self.settings.oidc_redirect_uri, 'scope': 'openid profile email',
                           'state': state, 'nonce': nonce, 'code_challenge': challenge,
                           'code_challenge_method': 'S256'})
        return metadata['authorization_endpoint'] + '?' + query, state

    async def exchange(self, data):
        metadata = await self.metadata()
        data = {**data, 'client_id': self.settings.oidc_client_id}
        if self.settings.oidc_client_secret:
            data['client_secret'] = self.settings.oidc_client_secret
        response = await self.http.post(metadata['token_endpoint'], data=data, timeout=5)
        if response.is_error:
            raise GatewayError(401, 'OIDC_TOKEN_REJECTED')
        return response.json()

    async def identity(self, tokens, nonce=None, expected_sub=None):
        metadata = await self.metadata()
        try:
            token = tokens['id_token']
            header = jwt.get_unverified_header(token)
            raw_key = next(k for k in metadata['keys'] if k['kid'] == header['kid'])
            key = jwt.PyJWK.from_dict(raw_key, algorithm='RS256').key
            claims = jwt.decode(token, key, algorithms=['RS256'], issuer=metadata['issuer'],
                                audience=self.settings.oidc_client_id,
                                options={'require': ['sub', 'exp', 'iat', 'iss', 'aud']})
            if nonce and not secrets.compare_digest(claims.get('nonce', ''), nonce):
                raise ValueError('nonce mismatch')
            if expected_sub and claims['sub'] != expected_sub:
                raise ValueError('subject mismatch')
            if (isinstance(claims['aud'], list) and len(claims['aud']) > 1
                    and claims.get('azp') != self.settings.oidc_client_id):
                raise ValueError('authorized party mismatch')
            return {'sub': claims['sub'], 'profile': {
                'id': claims['sub'], 'email': claims.get('email', ''),
                'display_name': claims.get('name', ''), 'roles': [], 'spaces': []}, 'tokens': tokens}
        except (jwt.PyJWTError, ValueError, KeyError, StopIteration, TypeError) as exc:
            raise GatewayError(401, 'INVALID_OIDC_TOKEN') from exc
