from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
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


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="run_status",
        ),
        CheckConstraint("dataset_version >= 1", name="run_dataset_version"),
        Index("ix_runs_owner_created", "created_by", "created_at", "id"),
        Index(
            "ix_runs_pending",
            "status",
            "created_at",
            "id",
            postgresql_where=text("status IN ('running', 'queued')"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    dataset_id: Mapped[str] = mapped_column(String)
    dataset_version: Mapped[int] = mapped_column(BigInteger)
    baseline_model: Mapped[str] = mapped_column(String)
    candidate_model: Mapped[str] = mapped_column(String)
    note: Mapped[str | None] = mapped_column(Text)
    examples: Mapped[list[dict[str, str | None]]] = mapped_column(JSONB, deferred=True)
    status: Mapped[str] = mapped_column(String)
    progress: Mapped[dict] = mapped_column(JSONB)
    metrics: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    mock: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_case_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trace_id: Mapped[str] = mapped_column(String)
    traceparent: Mapped[str | None] = mapped_column(String)


class ResultCase(Base):
    __tablename__ = "result_cases"
    __table_args__ = (
        CheckConstraint("position >= 1", name="case_position"),
        CheckConstraint("verdict IN ('ok', 'wrong', 'missing_source')", name="case_verdict"),
        UniqueConstraint("run_id", "position", name="uq_result_cases_run_position"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    position: Mapped[int]
    question: Mapped[str] = mapped_column(Text)
    expected: Mapped[str] = mapped_column(Text)
    baseline_answer: Mapped[str] = mapped_column(Text)
    candidate_answer: Mapped[str] = mapped_column(Text)
    verdict: Mapped[str] = mapped_column(String)
    baseline_ok: Mapped[bool]
    candidate_ok: Mapped[bool]
    source_document: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Idempotency(Base):
    __tablename__ = "idempotency_keys"

    owner_id: Mapped[str] = mapped_column(String, primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), unique=True)


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        Index("ix_outbox_pending", "next_attempt_at", postgresql_where=text("published_at IS NULL")),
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
