import asyncio
import json
from datetime import timedelta

import nats
import structlog
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
from prometheus_client import Counter
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import DeadLetter, Outbox, now
from app.events.consumer import consume

log = structlog.get_logger()
DLQ = Counter("ingest_event_dead_letters_total", "Events exhausted after five attempts", ["direction"])


class EventWorker:
    def __init__(self, settings, sessions, clients, redis):
        self.settings, self.sessions = settings, sessions
        self.clients, self.redis = clients, redis
        self.nc = None
        self.tasks = []
        self.subscriptions = []

    async def start(self):
        self.nc = await nats.connect(self.settings.nats_url, connect_timeout=5, max_reconnect_attempts=-1)
        self.js = self.nc.jetstream()
        subjects = [
            "documents.version.created.v1",
            "documents.deleted.v1",
        ]
        # Stream provisioning belongs to infrastructure; never create/replace a shared stream here.
        await self.js.stream_info(self.settings.nats_stream)
        for subject in subjects:
            durable = "ingest-" + subject.replace(".", "-")
            sub = await self.js.pull_subscribe(
                subject,
                durable=durable,
                stream=self.settings.nats_stream,
                config=ConsumerConfig(
                    durable_name=durable,
                    ack_policy=AckPolicy.EXPLICIT,
                    deliver_policy=DeliverPolicy.ALL,
                    ack_wait=60,
                ),
            )
            self.subscriptions.append(sub)
            self.tasks.append(asyncio.create_task(self.listen(sub)))
        self.tasks.append(asyncio.create_task(self.relay()))

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.nc:
            await self.nc.close()

    async def handle(self, message):
        async def heartbeat():
            while True:
                await asyncio.sleep(20)
                await message.in_progress()

        task = asyncio.create_task(heartbeat())
        try:
            await self._handle(message)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _handle(self, message):
        envelope = None
        try:
            decoded = json.loads(message.data)
            if not isinstance(decoded, dict):
                # Preserve the validation exception type for malformed CloudEvents.
                raise ValueError("CloudEvent must be an object")  # noqa: TRY004
            envelope = decoded
            async with self.sessions() as session, session.begin():
                await consume(session, envelope, self.clients, self.redis)
            await message.ack()
        except Exception as exc:
            attempt = message.metadata.num_delivered
            log.exception(
                "event_processing_failed", attempt=attempt, trace_id=(envelope or {}).get("correlationid")
            )
            if attempt >= 5:
                event_id = f"in:{message.subject}:{message.metadata.sequence.stream}"
                async with self.sessions() as session, session.begin():
                    await session.execute(
                        insert(DeadLetter)
                        .values(
                            id=event_id,
                            event=envelope or {"raw": message.data.decode(errors="replace")},
                            error=str(exc),
                            created_at=now(),
                        )
                        .on_conflict_do_nothing(index_elements=[DeadLetter.id])
                    )
                DLQ.labels("inbound").inc()
                await message.term()
            else:
                await message.nak(delay=2**attempt)

    async def listen(self, subscription):
        while True:
            try:
                for message in await subscription.fetch(batch=10, timeout=1):
                    await self.handle(message)
            except (TimeoutError, nats.errors.TimeoutError):
                continue
            except Exception:
                log.exception("subscription_failed", trace_id="worker")
                await asyncio.sleep(1)

    async def relay_once(self):
        async with self.sessions() as session, session.begin():
            rows = list(
                await session.scalars(
                    select(Outbox)
                    .where(
                        Outbox.published_at.is_(None), Outbox.attempts < 5, Outbox.next_attempt_at <= now()
                    )
                    .order_by(Outbox.created_at)
                    .with_for_update(skip_locked=True)
                    .limit(20)
                )
            )
            for row in rows:
                try:
                    await self.js.publish(
                        row.event["type"], json.dumps(row.event).encode(), headers={"Nats-Msg-Id": row.id}
                    )
                    row.published_at = now()
                except Exception as exc:
                    row.attempts += 1
                    row.next_attempt_at = now() + timedelta(seconds=2**row.attempts)
                    log.exception(
                        "outbox_publish_failed", event_id=row.id, trace_id=row.event.get("correlationid")
                    )
                    if row.attempts >= 5:
                        session.add(DeadLetter(id=f"out:{row.id}", event=row.event, error=str(exc)))
                        DLQ.labels("outbound").inc()

    async def relay(self):
        while True:
            try:
                await self.relay_once()
            except Exception:
                log.exception("outbox_relay_failed", trace_id="worker")
            await asyncio.sleep(0.5)


