import asyncio
import json
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import nats
import structlog
from prometheus_client import Counter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.db.models import DeadLetter, OutboxEvent
from app.events.producer import REVIEW_EVENT_TYPES, event_subject

log = structlog.get_logger()
PUBLISHED = Counter("dataset_outbox_published_total", "CloudEvents acknowledged by JetStream")
DEAD_LETTERS = Counter("dataset_outbox_dead_letters_total", "Outbox events that exhausted publish retries")
MAX_ATTEMPTS = 5


class OutboxRelay:
    def __init__(self, settings: Settings, sessions: async_sessionmaker):
        self.settings = settings
        self.sessions = sessions
        self.nc = None
        self.js = None
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.run(), name="dataset-outbox-relay")

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        if self.nc is not None:
            await self.nc.close()

    async def check_ready(self) -> None:
        if self.nc is None or not self.nc.is_connected or self.task is None or self.task.done():
            raise RuntimeError("Outbox relay is disconnected")
        for event_type in REVIEW_EVENT_TYPES.values():
            subject = event_subject(event_type)
            if await self.js.find_stream_name_by_subject(subject) != self.settings.nats_stream:
                raise RuntimeError("Dataset subject is routed to a different stream")

    async def run(self) -> None:
        stream_verified = False
        while True:
            try:
                if self.nc is None or self.nc.is_closed:
                    self.nc = await nats.connect(
                        self.settings.nats_url,
                        name="dataset-outbox",
                        connect_timeout=2,
                        reconnect_time_wait=2,
                        max_reconnect_attempts=1,
                    )
                    self.js = self.nc.jetstream(timeout=2)
                    stream_verified = False
                if not stream_verified:
                    await self.check_ready()
                    stream_verified = True
                if not self.nc.is_connected:
                    stream_verified = False
                elif await self.relay_once():
                    continue
            except Exception as exc:
                log.warning("outbox_relay_failed", error_type=type(exc).__name__)
                await asyncio.sleep(2)
                continue
            await asyncio.sleep(0.5)

    async def relay_once(self) -> bool:
        async with self.sessions.begin() as session:
            event = await session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.published_at.is_(None),
                    OutboxEvent.attempts < MAX_ATTEMPTS,
                    OutboxEvent.available_at <= datetime.now(UTC),
                )
                .order_by(OutboxEvent.available_at, OutboxEvent.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if event is None:
                return False

            payload = event.payload
            event_id = payload["id"]
            trace_id = payload["data"].get("correlation_id")
            try:
                await self.js.publish(
                    event_subject(event.event_type),
                    json.dumps(payload, ensure_ascii=False).encode(),
                    stream=self.settings.nats_stream,
                    timeout=2,
                    headers={"Nats-Msg-Id": event_id, "Content-Type": "application/cloudevents+json"},
                )
            except Exception as exc:
                event.attempts += 1
                now = datetime.now(UTC)
                if event.attempts == MAX_ATTEMPTS:
                    session.add(
                        DeadLetter(
                            id=event.id,
                            event_type=event.event_type,
                            payload=payload,
                            attempts=event.attempts,
                            error=str(exc)[:2048] or type(exc).__name__,
                            failed_at=now,
                        )
                    )
                else:
                    event.available_at = now + timedelta(seconds=2 ** (event.attempts - 1))
                log.warning(
                    "outbox_publish_failed",
                    event_id=event_id,
                    trace_id=trace_id,
                    attempt=event.attempts,
                    error_type=type(exc).__name__,
                )
            else:
                event.published_at = datetime.now(UTC)

        if event.published_at is not None:
            PUBLISHED.inc()
            log.info("outbox_published", event_id=event_id, trace_id=trace_id)
        elif event.attempts == MAX_ATTEMPTS:
            DEAD_LETTERS.inc()
            log.error("outbox_dead_lettered", event_id=event_id, trace_id=trace_id)
        return True
