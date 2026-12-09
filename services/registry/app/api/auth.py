from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Request

from app.domain.errors import Problem


@dataclass(frozen=True)
class Principal:
    id: str
    roles: tuple[str, ...]
    spaces: tuple[str, ...]
    act_token: str | None = None


def read_act_token(request: Request) -> str | None:
    token = request.headers.get("X-Act-Token")
    if token:
        return token
    scheme, _, credentials = request.headers.get("Authorization", "").partition(" ")
    return (credentials or None) if scheme.lower() == "bearer" else None


def claim_values(claims: dict, name: str) -> tuple[str, ...]:
    values = claims.get(name, [])
    if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
        raise ValueError(f"Invalid {name} claim")
    return tuple(values)


async def authenticate(request: Request) -> Principal:
    settings = request.app.state.settings
    token = read_act_token(request)
    dev = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev:
        parts = dev.split(":")
        if len(parts) != 3 or not parts[0] or "\x00" in parts[0]:
            raise Problem(401, "INVALID_TOKEN")
        subject, roles, spaces = parts
        return Principal(
            subject,
            tuple(filter(None, roles.split(","))),
            tuple(filter(None, spaces.split(","))),
            token,
        )
    if token:
        try:
            header = jwt.get_unverified_header(token)
            claims = jwt.decode(
                token,
                settings.act_keys[header["kid"]],
                algorithms=["EdDSA", "RS256"],
                issuer=settings.act_issuer,
                audience=settings.act_audience,
                options={"require": ["sub", "exp", "iat", "aud", "iss"]},
            )
            subject = claims["sub"]
            if not isinstance(subject, str) or not subject or "\x00" in subject:
                raise ValueError("Invalid subject")
            return Principal(
                subject, claim_values(claims, "roles"), claim_values(claims, "spaces"), token
            )
        except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
            raise Problem(401, "INVALID_TOKEN") from exc

    raise Problem(401, "AUTHENTICATION_REQUIRED")


User = Annotated[Principal, Depends(authenticate)]


async def require_admin(user: User) -> Principal:
    if "admin" not in user.roles:
        raise Problem(403, "FORBIDDEN")
    return user


Admin = Annotated[Principal, Depends(require_admin)]


def evaluation_headers(request: Request, principal: Principal) -> dict[str, str]:
    headers = {"X-Trace-Id": request.state.trace_id}
    if principal.act_token:
        headers["X-Act-Token"] = principal.act_token
    if request.app.state.settings.auth_dev_mode and (dev := request.headers.get("X-Dev-User")):
        headers["X-Dev-User"] = dev
    if request.state.traceparent:
        headers["traceparent"] = request.state.traceparent
    return headers
