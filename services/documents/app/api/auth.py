from dataclasses import dataclass

import jwt
from fastapi import Request

from app.domain.errors import Problem


@dataclass(frozen=True)
class Principal:
    id: str
    roles: tuple[str, ...]
    spaces: tuple[str, ...]
    groups: tuple[str, ...] = ()
    service: bool = False
    name: str | None = None

    @property
    def admin(self):
        return "admin" in self.roles


async def authenticate(request: Request) -> Principal:
    settings = request.app.state.settings
    dev_service = request.headers.get("X-Dev-Service")
    if settings.auth_dev_mode and dev_service is not None:
        subject = dev_service.strip()
        if not subject:
            raise Problem(401, "INVALID_TOKEN")
        return Principal(subject, roles=(), spaces=(), service=True)
    dev = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev and not request.url.path.startswith("/internal/"):
        try:
            subject, roles, spaces = dev.split(":")
            if not subject:
                raise ValueError()
            return Principal(
                subject, tuple(filter(None, roles.split(","))), tuple(filter(None, spaces.split(",")))
            )
        except ValueError as exc:
            raise Problem(401, "INVALID_TOKEN") from exc
    token = request.headers.get("X-Act-Token")
    if not token:
        authorization = request.headers.get("Authorization", "")
        if authorization.startswith("Bearer "):
            token = authorization[7:]
    if not token:
        raise Problem(401, "AUTHENTICATION_REQUIRED")
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") not in {"EdDSA", "RS256"}:
            raise ValueError()
        claims = jwt.decode(
            token,
            settings.act_keys[header["kid"]],
            algorithms=["EdDSA", "RS256"],
            audience=settings.act_audience,
            issuer=settings.act_issuer,
            options={"require": ["sub", "exp", "iat", "aud", "iss"]},
        )
        for field in ("roles", "spaces", "groups"):
            if not isinstance(claims.get(field, []), list) or not all(
                isinstance(x, str) and x for x in claims.get(field, [])
            ):
                raise ValueError()
        return Principal(
            claims["sub"],
            tuple(claims.get("roles", [])),
            tuple(claims.get("spaces", [])),
            tuple(claims.get("groups", [])),
            claims.get("actor_type") == "service",
            claims.get("name") if isinstance(claims.get("name"), str) else None,
        )
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as exc:
        raise Problem(401, "INVALID_TOKEN") from exc


def require_admin(user):
    if not user.admin:
        raise Problem(403, "ADMIN_REQUIRED")
