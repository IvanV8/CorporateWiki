from dataclasses import dataclass

import jwt
from fastapi import Request

from app.domain.errors import GatewayError


@dataclass(frozen=True)
class Principal:
    user: str
    roles: tuple[str, ...]
    spaces: tuple[str, ...] = ()


async def authenticate(request: Request) -> Principal:
    settings = request.app.state.settings
    dev = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev:
        parts = dev.split(":")
        if len(parts) == 3 and parts[0]:
            return Principal(parts[0], tuple(filter(None, parts[1].split(","))),
                             tuple(filter(None, parts[2].split(","))))
        raise GatewayError(401, "UNAUTHORIZED", "Invalid development identity")
    token = request.headers.get("X-Act-Token")
    if not token:
        scheme, _, value = request.headers.get("Authorization", "").partition(" ")
        token = value if scheme.lower() == "bearer" else None
    if not token:
        raise GatewayError(401, "UNAUTHORIZED", "Act token required")
    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in {"EdDSA", "RS256"}:
            raise ValueError("Unsupported signature algorithm")
        key = settings.act_keys[header["kid"]]
        claims = jwt.decode(token, key, algorithms=[algorithm], audience=settings.act_audience,
                            issuer=settings.act_issuer, options={"require": ["sub", "exp", "aud"]})
        roles, spaces = claims.get("roles", []), claims.get("spaces", [])
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("Invalid subject")
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            raise ValueError("Invalid roles")
        if not isinstance(spaces, list) or not all(isinstance(space, str) for space in spaces):
            raise ValueError("Invalid spaces")
        return Principal(claims["sub"], tuple(roles), tuple(spaces))
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        raise GatewayError(401, "UNAUTHORIZED", "Invalid act token") from None


def require_admin(principal: Principal):
    if "admin" not in principal.roles:
        raise GatewayError(403, "FORBIDDEN", "Administrator role required")
