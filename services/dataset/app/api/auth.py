from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.domain.errors import DatasetError

_bearer = HTTPBearer(auto_error=False, scheme_name="actToken", bearerFormat="JWT")


@dataclass(frozen=True)
class Principal:
    id: str
    roles: tuple[str, ...]
    spaces: tuple[str, ...]

    @property
    def admin(self) -> bool:
        return "admin" in self.roles


async def get_principal(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
) -> Principal:
    settings = request.app.state.settings
    dev_user = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev_user is not None:
        try:
            subject, roles, spaces = dev_user.split(":")
            if not subject:
                raise ValueError("Empty subject")
            return Principal(
                subject, tuple(filter(None, roles.split(","))), tuple(filter(None, spaces.split(",")))
            )
        except ValueError as exc:
            raise DatasetError(401, "INVALID_TOKEN", "Invalid X-Dev-User header") from exc

    token = request.headers.get("X-Act-Token") or (bearer.credentials if bearer else None)
    if not token:
        raise DatasetError(401, "AUTHENTICATION_REQUIRED", "An act token is required")

    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in ("EdDSA", "RS256"):
            raise ValueError("Unsupported signing algorithm")
        claims = jwt.decode(
            token,
            settings.act_keys[header["kid"]],
            algorithms=[algorithm],
            audience=settings.act_audience,
            issuer=settings.act_issuer,
            options={"require": ["sub", "exp", "iat", "aud", "iss"]},
        )
        roles = claims.get("roles", [])
        spaces = claims.get("spaces", [])
        for values in (roles, spaces):
            if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
                raise ValueError("Roles and spaces must be arrays of nonempty strings")
        if not claims["sub"]:
            raise ValueError("Empty subject")
        return Principal(claims["sub"], tuple(roles), tuple(spaces))
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as exc:
        raise DatasetError(401, "INVALID_TOKEN", "Invalid act token") from exc
