import asyncio
import json

import nats
import structlog
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
from prometheus_client import Counter

from app.db.repository import execute
from app.events.consumer import consume

log = structlog.get_logger()
DLQ = Counter("retrieval_dead_letters_total", "Events exhausted after five attempts")


class EventWorker:
    def __init__(self, settings, sessions):
        self.settings, self.sessions = settings, sessions
        self.nc = None
        self.tasks = []

    async def start(self):
        self.nc = await nats.connect(
            self.settings.nats_url, connect_timeout=5, max_reconnect_attempts=-1
        )
        self.js = self.nc.jetstream()
        await self.js.stream_info(self.settings.nats_stream)
        for subject in ("documents.metadata.updated.v1", "documents.deleted.v1"):
            durable = "retrieval-" + subject.replace(".", "-")
            subscription = await self.js.pull_subscribe(
                subject, durable=durable, stream=self.settings.nats_stream,
                config=ConsumerConfig(
                    durable_name=durable, ack_policy=AckPolicy.EXPLICIT,
                    deliver_policy=DeliverPolicy.ALL, ack_wait=60,
                ),
            )
            self.tasks.append(asyncio.create_task(self.listen(subscription)))

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.nc:
            await self.nc.close()

    async def handle(self, message):
        envelope = None
        try:
            envelope = json.loads(message.data)
            if not isinstance(envelope, dict):
                raise ValueError("CloudEvent must be an object")
            async with self.sessions() as session, session.begin():
                await consume(session, envelope)
            await message.ack()
        except Exception as exc:
            attempt = message.metadata.num_delivered
            log.exception("event_processing_failed", attempt=attempt,
                          trace_id=envelope.get("correlationid") if isinstance(envelope, dict) else None)
            if attempt < 5:
                await message.nak(delay=2**attempt)
                return
            async with self.sessions() as session, session.begin():
                await execute(session, """
                    INSERT INTO dead_letters(id,event,error)
                    VALUES (:id,CAST(:event AS jsonb),:error) ON CONFLICT DO NOTHING
                """, {"id": f"in:{message.subject}:{message.metadata.sequence.stream}",
                      "event": json.dumps(envelope or {"raw": message.data.decode(errors="replace")}),
                      "error": str(exc)})
            DLQ.inc()
            await message.term()

    async def listen(self, subscription):
        while True:
            try:
                for message in await subscription.fetch(batch=10, timeout=1):
                    await self.handle(message)
            except (TimeoutError, nats.errors.TimeoutError):
                continue
            except Exception:
                log.exception("subscription_failed")
                await asyncio.sleep(1)
