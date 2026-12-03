import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, tuple_, update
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
from app.domain.policy import ROLES
from app.domain.tokens import Actor, ulid


class Repository:
    def __init__(self, session: AsyncSession, cache: ScopeCache):
        self.session = session
        self.cache = cache

    async def require_user_admin(self, actor: Actor):
        try:
            await self.require_admin(actor)
        except AccessError as exc:
            if exc.status in (403, 404):
                raise AccessError(403, "ADMIN_REQUIRED", "Global admin role required") from exc
            raise

    async def find_user(self, user_id: str) -> User:
        user = await self.session.get(User, user_id)
        if user is None:
            raise AccessError(404, "USER_NOT_FOUND", "User not found")
        return user

    async def users_data(self, users: list[User]) -> list[dict]:
        ids = [user.id for user in users]
        roles = {user_id: set() for user_id in ids}
        spaces = {user_id: [] for user_id in ids}
        for user_id, role in await self.session.execute(select(UserRole.user_id, UserRole.role).where(
            UserRole.user_id.in_(ids),
        )):
            roles[user_id].add(role)
        for user_id, space_id in await self.session.execute(select(
            SpaceMember.user_id, SpaceMember.space_id,
        ).where(SpaceMember.user_id.in_(ids)).order_by(SpaceMember.space_id)):
            spaces[user_id].append(space_id)
        return [{"id": user.id, "email": user.email, "display_name": user.display_name,
                 "roles": sorted(roles[user.id]), "spaces": spaces[user.id],
                 "created_at": user.created_at} for user in users]

    async def user_data(self, user: User) -> dict:
        return (await self.users_data([user]))[0]

    @staticmethod
    def user_cursor(user: User) -> str:
        value = json.dumps([user.created_at.isoformat(), user.id]).encode()
        return base64.urlsafe_b64encode(value).decode().rstrip("=")

    @staticmethod
    def parse_user_cursor(cursor: str) -> tuple[datetime, str]:
        try:
            value = json.loads(base64.b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True,
            ))
            if not isinstance(value, list) or len(value) != 2 or not all(
                isinstance(item, str) for item in value
            ):
                raise ValueError("Invalid cursor shape")
            created_at = datetime.fromisoformat(value[0])
            if created_at.tzinfo is None:
                raise ValueError("Cursor timestamp must include timezone")
            return created_at, value[1]
        except (ValueError, TypeError) as exc:
            raise AccessError(422, "VALIDATION_ERROR", "Invalid user cursor") from exc

    async def list_users(self, actor, q=None, role=None, space_id=None, limit=50, cursor=None):
        await self.require_user_admin(actor)
        query = select(User)
        if q is not None:
            # User input is a literal substring, including SQL wildcard characters.
            query = query.where(or_(User.display_name.icontains(q, autoescape=True),
                                    User.email.icontains(q, autoescape=True)))
        if role is not None:
            query = query.where(exists(select(UserRole.id).where(
                UserRole.user_id == User.id, UserRole.role == role,
            )))
        if space_id is not None:
            query = query.where(exists(select(SpaceMember.user_id).where(
                SpaceMember.user_id == User.id, SpaceMember.space_id == space_id,
            )))
        if cursor is not None:
            query = query.where(tuple_(User.created_at, User.id) > self.parse_user_cursor(cursor))
        users = list((await self.session.scalars(
            query.order_by(User.created_at, User.id).limit(limit + 1),
        )).all())
        page = {"items": await self.users_data(users[:limit])}
        if len(users) > limit:
            page["next_cursor"] = self.user_cursor(users[limit - 1])
        return page

    async def update_user(self, user_id: str, body: dict, actor: Actor):
        # Serialize with membership/role changes, then recheck current admin privileges.
        await self.policy_lock()
        await self.require_user_admin(actor)
        user = await self.find_user(user_id)
        if "roles" in body and not set(body["roles"]) <= ROLES:
            raise AccessError(422, "VALIDATION_ERROR", "Unknown role")
        if user_id == actor.subject and "roles" in body and "admin" not in body["roles"]:
            raise AccessError(409, "SELF_DEMOTION", "Cannot remove your own admin role")
        before = await self.user_data(user)
        changed_fields = [field for field in ("roles", "spaces")
                          if field in body and set(body[field]) != set(before[field])]
        if "spaces" in changed_fields:
            requested = set(body["spaces"])
            found = set((await self.session.scalars(select(Space.id).where(
                Space.id.in_(requested),
            ))).all())
            if found != requested:
                raise AccessError(422, "VALIDATION_ERROR", "Unknown space")
            await self.session.execute(delete(SpaceMember).where(
                SpaceMember.user_id == user_id, SpaceMember.space_id.not_in(requested),
            ))
            # Retained memberships keep their existing per-space role and added_at.
            for space_id in sorted(requested - set(before["spaces"])):
                self.session.add(SpaceMember(user_id=user_id, space_id=space_id, role="viewer"))
        if "roles" in changed_fields:
            await self.session.execute(delete(UserRole).where(UserRole.user_id == user_id))
            for role in sorted(set(body["roles"])):
                self.session.add(UserRole(user_id=user_id, role=role))
        if changed_fields:
            await self.changed("policy_updated", actor.subject, subject_id=user_id)
            event_type = "access.user.changed.v1"
            event_id = ulid()
            now = datetime.now(UTC).isoformat()
            self.session.add(Outbox(id=event_id, event_type=event_type, payload={
                "specversion": "1.0", "id": event_id, "source": "access", "type": event_type,
                "time": now, "datacontenttype": "application/json",
                "data": {"actor": {"type": "user", "id": actor.subject}, "user_id": user_id,
                         "changed_fields": changed_fields},
            }))
            await self.session.flush()
        return await self.user_data(user)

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
