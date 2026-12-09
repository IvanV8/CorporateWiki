from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')", "job_status"),
        CheckConstraint("method IN ('sft', 'lora', 'qlora')", "job_method"),
        CheckConstraint("dataset_version >= 1", "job_dataset_version"),
        CheckConstraint("examples_used >= 0", "job_examples_used"),
        Index("ix_jobs_owner_created", "created_by", "created_at", "id"),
        Index("ix_jobs_status_created", "status", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    dataset_id: Mapped[str] = mapped_column(String)
    dataset_version: Mapped[int] = mapped_column(BigInteger)
    base_model: Mapped[str] = mapped_column(String)
    method: Mapped[str] = mapped_column(String)
    hyperparams: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    examples_used: Mapped[int] = mapped_column(BigInteger)
    examples: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), deferred=True
    )
    status: Mapped[str] = mapped_column(String)
    progress: Mapped[dict] = mapped_column(JSONB)
    log: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    artifact_uri: Mapped[str | None] = mapped_column(String)
    error: Mapped[str | None] = mapped_column(Text)
    mock: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trace_id: Mapped[str] = mapped_column(String)
    traceparent: Mapped[str | None] = mapped_column(String)


def append_log(job: Job, level: str, message: str) -> None:
    job.log = [*job.log, {"at": now().isoformat(), "level": level, "message": message}]


class Idempotency(Base):
    __tablename__ = "idempotency_keys"

    owner_id: Mapped[str] = mapped_column(String, primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)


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
