import asyncio
import json
from datetime import timedelta

import structlog
from nats.aio.client import Client
from prometheus_client import Counter
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.config import Settings
from app.db.models import DeadLetter, Outbox, now
from app.events.envelope import SUBJECTS

log = structlog.get_logger()
DLQ = Counter("training_dead_letters_total", "Training events exhausted after five attempts")
MAX_ATTEMPTS = 5


class OutboxWorker:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]):
        self.settings = settings
        self.sessions = sessions
        self.nc = None
        self.js = None

    @property
    def ready(self) -> bool:
        return self.js is not None and self.nc is not None and self.nc.is_connected

    async def relay_once(self) -> None:
        previous = aliased(Outbox)
        earlier_pending = (
            select(previous.id)
            .where(
                previous.event["subject"].as_string() == Outbox.event["subject"].as_string(),
                tuple_(previous.created_at, previous.id) < tuple_(Outbox.created_at, Outbox.id),
                previous.published_at.is_(None),
                previous.attempts < MAX_ATTEMPTS,
            )
            .exists()
        )
        dead_letters = 0
        async with self.sessions() as db, db.begin():
            rows = await db.scalars(
                select(Outbox)
                .where(
                    Outbox.published_at.is_(None),
                    Outbox.attempts < MAX_ATTEMPTS,
                    Outbox.next_attempt_at <= now(),
                    ~earlier_pending,
                )
                .order_by(Outbox.created_at, Outbox.id)
                .with_for_update(skip_locked=True)
                .limit(20)
            )
            for row in rows:
                try:
                    await self.js.publish(
                        row.event["type"],
                        json.dumps(row.event).encode(),
                        stream=self.settings.nats_stream,
                        headers={"Nats-Msg-Id": row.id},
                        timeout=2,
                    )
                except Exception as exc:
                    row.attempts += 1
                    row.next_attempt_at = now() + timedelta(seconds=2 ** (row.attempts - 1))
                    traceparent = row.event.get("traceparent", "")
                    log.exception(
                        "outbox_publish_failed",
                        event_id=row.id,
                        attempt=row.attempts,
                        trace_id=traceparent.partition("-")[2].partition("-")[0] or None,
                    )
                    if row.attempts == MAX_ATTEMPTS:
                        db.add(DeadLetter(id=row.id, event=row.event, error=str(exc)))
                        dead_letters += 1
                else:
                    row.published_at = now()
        if dead_letters:
            DLQ.inc(dead_letters)

    async def run(self) -> None:
        while True:
            self.nc = Client()
            try:
                await self.nc.connect(
                    self.settings.nats_url, connect_timeout=2, allow_reconnect=False, max_reconnect_attempts=1
                )
                js = self.nc.jetstream(timeout=2)
                for subject in SUBJECTS:
                    stream = await js.find_stream_name_by_subject(subject)
                    if stream != self.settings.nats_stream:
                        raise RuntimeError(f"{subject} is not captured by stream {self.settings.nats_stream}")
                self.js = js
                while self.nc.is_connected:
                    try:
                        await self.relay_once()
                    except Exception:
                        log.exception("outbox_relay_failed")
                    await asyncio.sleep(0.5)
            except Exception:
                log.exception("training_nats_unavailable", stream=self.settings.nats_stream)
            finally:
                self.js = None
                await self.nc.close()
                self.nc = None
            await asyncio.sleep(1)
