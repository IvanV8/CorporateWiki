from typing import Annotated

from fastapi import Depends, Request

from app.db.repository import Repository
from app.domain.errors import AccessError
from app.domain.policy import ROLES
from app.domain.tokens import Actor


def actor(request: Request) -> Actor:
    settings = request.app.state.settings
    token = request.headers.get("X-Act-Token")
    if token:
        return request.app.state.tokens.verify(token)
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        return request.app.state.tokens.verify(authorization[7:])
    dev_user = request.headers.get("X-Dev-User")
    if settings.auth_dev_mode and dev_user:
        try:
            subject, roles, spaces = dev_user.split(":")
            roles = roles.split(",") if roles else []
            spaces = spaces.split(",") if spaces else []
            if not subject or not set(roles) <= ROLES:
                raise ValueError("Invalid development identity")
            return Actor(subject, roles, spaces)
        except ValueError as exc:
            raise AccessError(401, "UNAUTHORIZED", "Invalid development identity") from exc
    raise AccessError(401, "UNAUTHORIZED", "Act token required")


def dev_only(request: Request):
    if request.app.state.settings.env != "dev":
        raise AccessError(404, "NOT_FOUND", "Route not found")


async def repository(request: Request):
    async with request.app.state.sessions() as session:
        # Mutating routes commit explicitly BEFORE sending a successful response.
        # The session context rolls back any unfinished read or failed transaction.
        yield Repository(session, request.app.state.cache)


async def gateway(request: Request, repo: Annotated[Repository, Depends(repository)]):
    # This extension comes from the TLS server, never from an HTTP header.
    tls = request.scope.get("extensions", {}).get("tls", {})
    if tls.get("client_cert_name") in request.app.state.settings.gateway_identities:
        return
    settings = request.app.state.settings
    if settings.auth_dev_mode:
        dev_gateway = request.headers.get("X-Dev-Gateway")
        if dev_gateway and dev_gateway in settings.gateway_identities:
            return
    if settings.env == "dev" and settings.auth_dev_mode:
        await repo.require_admin(actor(request))
        return
    raise AccessError(403, "FORBIDDEN", "Verified gateway mTLS identity required")
