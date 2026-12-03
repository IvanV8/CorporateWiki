from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.policy import ROLES

Role = Literal["admin", "editor", "viewer"]
Action = Literal["document.read", "document.write", "document.delete", "space.manage",
                 "chat.ask", "audit.read", "index.admin"]
ACL = Literal["space_members", "all_employees", "explicit"]


class Principal(BaseModel):
    id: str
    email: str
    display_name: str
    roles: list[Role]
    spaces: list[str]


class User(Principal):
    created_at: datetime


class UserPage(BaseModel):
    items: list[User]
    next_cursor: str | None = None


class UpdateUserRequest(BaseModel):
    roles: list[str] = Field(default_factory=list)
    spaces: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set & {"roles", "spaces"}:
            raise ValueError("At least one of roles or spaces is required")
        if not set(self.roles) <= ROLES:
            raise ValueError("Unknown role")
        return self


class EffectiveScope(BaseModel):
    subject: str
    spaces: list[str]
    roles: list[Role]
    spaces_version: int
    expires_at: datetime


class TokenRequest(BaseModel):
    subject: str
    aud: Literal["consultant-internal"] = "consultant-internal"
    session_id: str = ""
    ttl_seconds: int = Field(default=60, ge=15, le=120, strict=True)


class ActToken(BaseModel):
    token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 - OAuth token type, not a secret.
    expires_in: int
    scope: EffectiveScope


class Resource(BaseModel):
    type: Literal["document", "space", "session", "global"]
    id: str | None = None
    space_id: str | None = None


class AuthorizeRequest(BaseModel):
    subject: str
    action: Action
    resource: Resource
    context: dict[str, Any] | None = None


class AuthorizeResponse(BaseModel):
    allow: bool
    reason: str
    policy_version: int


class CreateSpaceRequest(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,63}$")
    title: str = Field(max_length=200)
    acl_policy: ACL


class Space(BaseModel):
    id: str
    slug: str
    title: str
    acl_policy: ACL
    member_count: int


class Spaces(BaseModel):
    items: list[Space]


class MemberRequest(BaseModel):
    user_id: str
    role: Role


class Member(MemberRequest):
    model_config = ConfigDict(from_attributes=True)
    added_at: datetime


class Members(BaseModel):
    items: list[Member]


class DevUser(BaseModel):
    id: str = Field(min_length=1)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    display_name: str
    roles: list[Role]
    spaces: list[str]
