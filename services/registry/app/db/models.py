from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class ModelVersion(Base):
    __tablename__ = "model_versions"
    __table_args__ = (
        CheckConstraint("kind IN ('base', 'adapter')", name="ck_model_versions_kind"),
        CheckConstraint(
            "status IN ('registered', 'evaluated', 'deployed', 'retired')", name="ck_model_versions_status"
        ),
        CheckConstraint("version >= 1 AND version = trunc(version)", name="ck_model_versions_version"),
        UniqueConstraint("alias", "version", name="uq_model_versions_alias_version"),
        Index(
            "uq_model_versions_active_alias",
            "alias",
            unique=True,
            postgresql_where=text("status = 'deployed'"),
        ),
        Index("ix_model_versions_created", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    alias: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String)
    base_model: Mapped[str] = mapped_column(String(200))
    version: Mapped[int | Decimal] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(String)
    artifact_uri: Mapped[str | None] = mapped_column(String(500))
    dataset_id: Mapped[str | None] = mapped_column(String)
    evaluation_id: Mapped[str | None] = mapped_column(String)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint("action IN ('deploy', 'rollback')", name="ck_deployments_action"),
        Index("ix_deployments_created", "created_at", "id"),
        Index("ix_deployments_alias_created", "alias", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    alias: Mapped[str] = mapped_column(String(100))
    model_version_id: Mapped[str] = mapped_column(ForeignKey("model_versions.id"))
    action: Mapped[str] = mapped_column(String)
    previous_version_id: Mapped[str | None] = mapped_column(ForeignKey("model_versions.id"))
    actor: Mapped[str] = mapped_column(String)
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"

    operation: Mapped[str] = mapped_column(String, primary_key=True)
    owner_id: Mapped[str] = mapped_column(String, primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSONB)


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        Index(
            "ix_outbox_pending",
            "next_attempt_at",
            postgresql_where=text("published_at IS NULL AND attempts < 5"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    event: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DeadLetter(Base):
    __tablename__ = "dead_letters"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    event: Mapped[dict] = mapped_column(JSONB)
    error: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
