from dataclasses import dataclass

import jwt
from fastapi import Request


class Problem(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


@dataclass
class Principal:
    id: str
    roles: list[str]
    spaces: list[str]


async def admin(request: Request) -> Principal:
    settings = request.app.state.settings
    dev = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev:
        parts = dev.split(":")
        if len(parts) != 3 or not parts[0]:
            raise Problem(401, "INVALID_TOKEN")
        principal = Principal(
            parts[0], list(filter(None, parts[1].split(","))), list(filter(None, parts[2].split(",")))
        )
    else:
        token = request.headers.get("X-Act-Token")
        if not token:
            authorization = request.headers.get("Authorization", "")
            token = authorization[7:] if authorization.lower().startswith("bearer ") else None
        if not token:
            raise Problem(401, "AUTH_REQUIRED")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in {"EdDSA", "RS256"}:
                raise ValueError("Invalid algorithm")
            key = settings.act_keys[header["kid"]]
            claims = jwt.decode(
                token,
                key,
                algorithms=["EdDSA", "RS256"],
                audience=settings.act_audience,
                issuer=settings.act_issuer,
                options={"require": ["sub", "exp", "iat", "aud"]},
            )
            roles, spaces = claims.get("roles", []), claims.get("spaces", [])
            if not all(isinstance(v, list) and all(isinstance(i, str) for i in v) for v in (roles, spaces)):
                raise ValueError("Invalid scope")
            principal = Principal(claims["sub"], roles, spaces)
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            raise Problem(401, "INVALID_TOKEN") from None
    if "admin" not in principal.roles:
        raise Problem(403, "ADMIN_REQUIRED")
    return principal
