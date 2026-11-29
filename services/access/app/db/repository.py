import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    IdempotencyRecord,
    Outbox,
    PolicyState,
    SigningKey,
    Space,
    SpaceMember,
    User,
    UserRole,
)
from app.domain.cache import ScopeCache
from app.domain.errors import AccessError
from app.domain.tokens import Actor, ulid


class Repository:
    def __init__(self, session: AsyncSession, cache: ScopeCache):
        self.session = session
        self.cache = cache

    async def active_user(self, subject: str) -> User:
        user = await self.session.scalar(select(User).where(User.id == subject, User.is_active.is_(True)))
        if user is None:
            raise AccessError(404, "NOT_FOUND", "Active user not found")
        return user

    async def scope(self, subject: str) -> dict:
        await self.active_user(subject)
        # Read DB version on EVERY call, including cache hits. DB failure is always closed.
        version = await self.session.scalar(select(PolicyState.version).where(PolicyState.id == 1))
        if version is None:
            raise AccessError(503, "DATABASE_UNAVAILABLE", "Policy state is not initialized")
        cached = await self.cache.get(subject, version)
        if cached is not None:
            return cached
        member = exists(select(SpaceMember.space_id).where(
            SpaceMember.space_id == Space.id, SpaceMember.user_id == subject,
        ))
        spaces = list((await self.session.scalars(select(Space.id).where(
            or_(Space.acl_policy == "all_employees", member),
        ).order_by(Space.id))).all())
        roles_query = select(UserRole.role).where(UserRole.user_id == subject).union(
            select(SpaceMember.role).where(SpaceMember.user_id == subject),
        )
        roles = sorted((await self.session.scalars(roles_query)).all())
        result = {"subject": subject, "spaces": spaces, "roles": roles,
                  "spaces_version": version,
                  "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat()}
        await self.cache.put(subject, version, result)
        return result

    async def require_admin(self, actor: Actor):
        # Global admin must be present both in the signed token and in current DB state.
        await self.active_user(actor.subject)
        admin = await self.session.scalar(select(UserRole.id).where(
            UserRole.user_id == actor.subject, UserRole.role == "admin", UserRole.space_id.is_(None),
        ))
        if "admin" not in actor.roles or admin is None:
            raise AccessError(403, "FORBIDDEN", "Global admin role required")

    async def visible_space(self, space_id: str, actor: Actor):
        scope = await self.scope(actor.subject)
        space = await self.session.scalar(select(Space).where(
            Space.id == space_id, Space.id.in_(actor.spaces), Space.id.in_(scope["spaces"]),
        ))
        if space is None:
            raise AccessError(404, "NOT_FOUND", "Space not found")
        return space

    async def list_spaces(self, actor: Actor) -> list[dict]:
        scope = await self.scope(actor.subject)
        count = select(func.count()).select_from(SpaceMember).where(
            SpaceMember.space_id == Space.id,
        ).correlate(Space).scalar_subquery()
        rows = await self.session.execute(select(Space, count).where(
            Space.id.in_(actor.spaces), Space.id.in_(scope["spaces"]),
        ).order_by(Space.id))
        return [self.space_data(space, member_count) for space, member_count in rows]

    @staticmethod
    def space_data(space, member_count=0):
        return {"id": space.id, "slug": space.slug, "title": space.title,
                "acl_policy": space.acl_policy, "member_count": member_count}

    async def policy_lock(self):
        state = await self.session.scalar(select(PolicyState).where(
            PolicyState.id == 1,
        ).with_for_update())
        if state is None:
            raise AccessError(503, "DATABASE_UNAVAILABLE", "Policy state is not initialized")

    async def changed(self, change_type, actor, space_id=None, subject_id=None, role=None):
        version = await self.session.scalar(update(PolicyState).where(PolicyState.id == 1).values(
            version=PolicyState.version + 1,
        ).returning(PolicyState.version))
        if version is None:
            raise AccessError(503, "DATABASE_UNAVAILABLE", "Policy state is not initialized")
        now = datetime.now(UTC).isoformat()
        event_id = ulid()
        data = {"change_type": change_type, "policy_version": version, "occurred_at": now,
                "effective_scope_ttl_seconds": 120, "actor": {"type": "user", "id": actor}}
        for key, value in (("space_id", space_id), ("subject_id", subject_id), ("role", role)):
            if value is not None:
                data[key] = value
        event_type = "access.policy.changed.v1"
        self.session.add(Outbox(id=event_id, event_type=event_type, payload={
            "specversion": "1.0", "id": event_id, "source": "access", "type": event_type,
            "time": now, "datacontenttype": "application/json", "data": data,
        }))

    async def create_space(self, actor: Actor, body: dict, key: str):
        await self.require_admin(actor)
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        await self.session.execute(insert(IdempotencyRecord).values(
            subject=actor.subject, key=key, fingerprint=fingerprint,
        ).on_conflict_do_nothing())
        record = await self.session.scalar(select(IdempotencyRecord).where(
            IdempotencyRecord.subject == actor.subject, IdempotencyRecord.key == key,
        ).with_for_update())
        if record.fingerprint != fingerprint:
            raise AccessError(409, "IDEMPOTENCY_CONFLICT", "Key was used with a different request")
        if record.response is not None:
            return record.response
        await self.policy_lock()
        space = Space(id=body["slug"], **body)
        self.session.add(space)
        await self.session.flush()
        # Creator membership keeps a newly created space inside the creator's effective scope.
        self.session.add(SpaceMember(space_id=space.id, user_id=actor.subject, role="admin"))
        await self.changed("space_created", actor.subject, space_id=space.id)
        record.response = self.space_data(space, 1)
        return record.response

    async def list_members(self, space_id, actor):
        await self.require_admin(actor)
        await self.visible_space(space_id, actor)
        return list((await self.session.scalars(select(SpaceMember).where(
            SpaceMember.space_id == space_id,
        ).order_by(SpaceMember.user_id))).all())

    async def set_member(self, space_id, body, actor):
        await self.require_admin(actor)
        await self.visible_space(space_id, actor)
        await self.active_user(body["user_id"])
        await self.policy_lock()
        member = await self.session.get(SpaceMember, (space_id, body["user_id"]))
        if member is not None and member.role == body["role"]:
            return member
        change = "member_added" if member is None else "role_changed"
        if member is None:
            member = SpaceMember(space_id=space_id, **body)
            self.session.add(member)
        else:
            member.role = body["role"]
        await self.changed(change, actor.subject, space_id, body["user_id"], body["role"])
        await self.session.flush()
        return member

    async def seed(self, body: dict):
        await self.policy_lock()
        user = await self.session.get(User, body["id"])
        created = user is None
        roles = set((await self.session.scalars(select(UserRole.role).where(
            UserRole.user_id == body["id"], UserRole.space_id.is_(None),
        ))).all())
        spaces = set((await self.session.scalars(select(SpaceMember.space_id).where(
            SpaceMember.user_id == body["id"],
        ))).all())
        changed = created or roles != set(body["roles"]) or spaces != set(body["spaces"])
        if created:
            user = User(id=body["id"], email=body["email"], display_name=body["display_name"])
            self.session.add(user)
        else:
            user.email = body["email"]
            user.display_name = body["display_name"]
        await self.session.flush()
        if changed:
            await self.session.execute(delete(UserRole).where(UserRole.user_id == user.id))
            await self.session.execute(delete(SpaceMember).where(SpaceMember.user_id == user.id))
            for role in sorted(set(body["roles"])):
                self.session.add(UserRole(user_id=user.id, role=role))
            for space_id in sorted(set(body["spaces"])):
                await self.session.execute(insert(Space).values(
                    id=space_id, slug=space_id, title=space_id, acl_policy="space_members",
                ).on_conflict_do_nothing())
                self.session.add(SpaceMember(space_id=space_id, user_id=user.id, role="viewer"))
            await self.changed("policy_updated", user.id, subject_id=user.id)
        await self.session.flush()
        return user, created

    async def signing_key(self, kid, pem):
        # First deployment registers public metadata; existing revoked keys stay revoked.
        await self.session.execute(insert(SigningKey).values(
            kid=kid, alg="EdDSA", public_pem=pem, active=True,
        ).on_conflict_do_nothing())
        key = await self.session.get(SigningKey, kid)
        if not key.active or key.alg != "EdDSA" or key.public_pem != pem:
            raise AccessError(503, "SIGNING_UNAVAILABLE", "Configured signing key is inactive or mismatched")
