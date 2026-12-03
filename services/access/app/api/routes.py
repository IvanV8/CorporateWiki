from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import or_, select

from app.api import schemas as s
from app.api.dependencies import actor, dev_only, gateway, repository
from app.db.models import Space, SpaceMember, UserRole
from app.db.repository import Repository
from app.domain.errors import AccessError
from app.domain.policy import decide
from app.domain.tokens import Actor

router = APIRouter()


@router.get("/v1/users", operation_id="access.listUsers", response_model=s.UserPage,
            response_model_exclude_none=True)
async def users(
    who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)],
    q: str | None = Query(default=None, max_length=200), role: s.Role | None = None,
    space_id: str | None = None, limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
):
    return await repo.list_users(who, q, role, space_id, limit, cursor)


@router.get("/v1/users/{userId}", operation_id="access.getUser", response_model=s.User)
async def user(
    userId: str, who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)],
):
    await repo.require_user_admin(who)
    return await repo.user_data(await repo.find_user(userId))


@router.patch("/v1/users/{userId}", operation_id="access.updateUser", response_model=s.User)
async def update_user(
    userId: str, body: s.UpdateUserRequest, who: Annotated[Actor, Depends(actor)],
    repo: Annotated[Repository, Depends(repository)],
):
    result = await repo.update_user(userId, body.model_dump(exclude_unset=True), who)
    await repo.session.commit()
    return result


@router.get("/v1/me", operation_id="access.getMe", response_model=s.Principal)
async def me(who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)]):
    user = await repo.active_user(who.subject)
    scope = await repo.scope(who.subject)
    # Scope is narrowed in SQL for the list endpoint; this endpoint has no resource rows.
    return {"id": user.id, "email": user.email, "display_name": user.display_name,
            "roles": scope["roles"], "spaces": scope["spaces"]}


@router.post("/v1/tokens:act", operation_id="access.issueActToken", response_model=s.ActToken,
             dependencies=[Depends(gateway)])
async def issue(body: s.TokenRequest, request: Request, repo: Annotated[Repository, Depends(repository)]):
    scope = await repo.scope(body.subject)
    settings = request.app.state.settings
    kid = settings.act_signing_kid
    if kid is None:
        raise AccessError(503, "SIGNING_UNAVAILABLE", "No signing key configured")
    await repo.signing_key(kid, settings.act_keys[kid])
    token = request.app.state.tokens.issue(
        body.subject, scope["roles"], scope["spaces"], body.session_id, body.ttl_seconds,
    )
    await repo.session.commit()
    scope = {**scope, "expires_at": (datetime.now(UTC) + timedelta(seconds=body.ttl_seconds)).isoformat()}
    return {"token": token, "token_type": "Bearer", "expires_in": body.ttl_seconds, "scope": scope}


@router.post("/v1/authorize", operation_id="access.authorize", response_model=s.AuthorizeResponse)
async def authorize(body: s.AuthorizeRequest, who: Annotated[Actor, Depends(actor)],
                    repo: Annotated[Repository, Depends(repository)]):
    if body.subject != who.subject:
        await repo.require_admin(who)
    scope = await repo.scope(body.subject)
    resource = body.resource.model_dump(exclude_none=True)
    space_id = resource.get("space_id") or (resource.get("id") if resource["type"] == "space" else None)
    # Scoped roles never grant privileges in another space or on a global resource.
    role_query = select(UserRole.role).where(
        UserRole.user_id == body.subject,
        UserRole.space_id.is_(None) if space_id is None else or_(
            UserRole.space_id.is_(None), UserRole.space_id == space_id,
        ),
    )
    if space_id is not None:
        role_query = role_query.union(select(SpaceMember.role).where(
            SpaceMember.user_id == body.subject, SpaceMember.space_id == space_id,
        ))
    if body.subject == who.subject:
        # Intersections are applied in SQL, including the token's narrowing scope.
        role_scope = role_query.subquery()
        role_query = select(role_scope.c.role).where(role_scope.c.role.in_(who.roles))
    roles = list((await repo.session.scalars(role_query)).all())
    space_query = select(Space.id).where(Space.id.in_(scope["spaces"]))
    if body.subject == who.subject:
        space_query = space_query.where(Space.id.in_(who.spaces))
    spaces = list((await repo.session.scalars(space_query)).all())
    allow, reason = decide(roles, spaces, body.action, resource)
    return {"allow": allow, "reason": reason, "policy_version": scope["spaces_version"]}


@router.get("/v1/spaces", operation_id="access.listSpaces", response_model=s.Spaces)
async def spaces(who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)]):
    return {"items": await repo.list_spaces(who)}


@router.post("/v1/spaces", operation_id="access.createSpace", response_model=s.Space, status_code=201)
async def create_space(body: s.CreateSpaceRequest, who: Annotated[Actor, Depends(actor)],
                       repo: Annotated[Repository, Depends(repository)],
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                           min_length=1, max_length=255)):
    # Slug is itself unique; absent a header it is the natural idempotency key.
    result = await repo.create_space(who, body.model_dump(), idempotency_key or f"space:{body.slug}")
    await repo.session.commit()
    return result


@router.get("/v1/spaces/{spaceId}/members", operation_id="access.listMembers", response_model=s.Members)
async def members(
    spaceId: str, who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)],
):
    return {"items": await repo.list_members(spaceId, who)}


@router.put("/v1/spaces/{spaceId}/members", operation_id="access.setMember", response_model=s.Member)
async def set_member(spaceId: str, body: s.MemberRequest, who: Annotated[Actor, Depends(actor)],
                     repo: Annotated[Repository, Depends(repository)]):
    result = await repo.set_member(spaceId, body.model_dump(), who)
    await repo.session.commit()
    return result


@router.get("/internal/v1/principals/{userId}/scope", operation_id="access.getEffectiveScope",
            response_model=s.EffectiveScope)
async def effective_scope(
    userId: str, who: Annotated[Actor, Depends(actor)], repo: Annotated[Repository, Depends(repository)],
):
    if userId != who.subject:
        await repo.require_admin(who)
    return await repo.scope(userId)


@router.post("/internal/dev/users", response_model=s.Principal, status_code=201,
             include_in_schema=False, dependencies=[Depends(dev_only)])
async def dev_user(body: s.DevUser, response: Response, repo: Annotated[Repository, Depends(repository)]):
    user, created = await repo.seed(body.model_dump())
    await repo.session.commit()
    response.status_code = 201 if created else 200
    scope = await repo.scope(user.id)
    return {"id": user.id, "email": user.email, "display_name": user.display_name,
            "roles": scope["roles"], "spaces": scope["spaces"]}
