import asyncio
import hashlib
import json

import nats
import structlog
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
from prometheus_client import Counter, Gauge

from app.db.repository import append, maintain
from app.domain.events import AuditEvent, map_event

log = structlog.get_logger()
WRITE_ERRORS = Counter("audit_write_errors_total", "Failed audit writes")
DLQ = Counter("audit_dead_letters_total", "Exhausted or invalid events")
RETRY_DEPTH = Gauge("audit_retry_depth", "Pending disk retries")
DLQ_DEPTH = Gauge("audit_dlq_depth", "Disk dead letters")


class EventWorker:
    def __init__(self, settings, sessions, retry):
        self.settings, self.sessions, self.retry = settings, sessions, retry
        self.nc = None
        self.tasks = []
        self.subscriptions = []
        self.connected = False

    async def write(self, event):
        async with self.sessions() as session, session.begin():
            return await append(session, event)

    async def accept(self, event):
        try:
            return await self.write(event)
        except Exception as exc:
            WRITE_ERRORS.inc()
            log.warning(
                "audit_write_failed",
                event_id=event.event_id,
                trace_id=event.trace_id,
                error=type(exc).__name__,
            )
            # A disk failure propagates: the bus message must remain unacknowledged.
            return await self.retry.enqueue(event, type(exc).__name__)

    async def handle(self, message):
        try:
            envelope = json.loads(message.data)
            if not isinstance(envelope, dict):
                raise ValueError("Invalid envelope")
            event = map_event(envelope)
        except (ValueError, KeyError, TypeError, AttributeError):
            if message.metadata.num_delivered < 5:
                await message.nak(delay=2 ** (message.metadata.num_delivered - 1))
                return
            digest = hashlib.sha256(message.data).hexdigest()
            await asyncio.to_thread(
                self.retry.invalid, f"invalid:{message.subject}:{message.metadata.sequence.stream}", digest
            )
            DLQ.inc()
            await message.term()
            return
        await self.accept(event)
        await message.ack()

    async def listen(self, subscription):
        while True:
            try:
                for message in await subscription.fetch(batch=10, timeout=1):
                    try:
                        await self.handle(message)
                    except Exception as exc:
                        log.warning("audit_delivery_retained", trace_id=None, error=type(exc).__name__)
                        await message.nak(delay=2)
            except (TimeoutError, nats.errors.TimeoutError):
                continue
            except Exception as exc:
                log.warning("audit_subscription_error", trace_id=None, error=type(exc).__name__)
                await asyncio.sleep(1)

    async def connect(self):
        while True:
            try:
                self.nc = await nats.connect(
                    self.settings.nats_url, connect_timeout=3, max_reconnect_attempts=-1
                )
                js = self.nc.jetstream()
                info = await js.stream_info(self.settings.nats_stream)
                configured = info.config.subjects or []
                # Bind only filters covered by this existing stream. Never modify shared infrastructure.
                for domain in ("documents", "ingest", "chat", "access", "models"):
                    for prefix in ("", "events."):
                        subject = f"{prefix}{domain}.>"
                        sample = f"{prefix}{domain}.example.v1"
                        if not any(matches(pattern, sample) for pattern in configured):
                            continue
                        durable = "audit-" + subject.replace(".", "-").replace(">", "all")
                        sub = await js.pull_subscribe(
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
                if not self.subscriptions:
                    raise ValueError("No audit subjects in configured stream")
                self.connected = True
                await asyncio.gather(*(self.listen(s) for s in self.subscriptions))
            except Exception as exc:
                log.warning("audit_bus_unavailable", trace_id=None, error=type(exc).__name__)
            finally:
                self.connected = False
                self.subscriptions.clear()
                if self.nc:
                    await self.nc.close()
            await asyncio.sleep(3)

    async def retry_once(self):
        for row in await asyncio.to_thread(self.retry.due):
            event = AuditEvent.model_validate_json(row["event"])
            try:
                await self.write(event)
            except Exception as exc:
                WRITE_ERRORS.inc()
                if await asyncio.to_thread(self.retry.failed, row, type(exc).__name__):
                    DLQ.inc()
            else:
                await asyncio.to_thread(self.retry.succeeded, event.event_id)
        retry, dlq = await asyncio.to_thread(self.retry.depths)
        RETRY_DEPTH.set(retry)
        DLQ_DEPTH.set(dlq)

    async def retries(self):
        while True:
            try:
                await self.retry_once()
            except Exception as exc:
                log.warning("audit_retry_error", trace_id=None, error=type(exc).__name__)
            await asyncio.sleep(0.5)

    async def partitions(self):
        while True:
            try:
                async with self.sessions() as session, session.begin():
                    await maintain(session, self.settings.audit_retention_days)
                delay = 3600
            except Exception as exc:
                log.warning("audit_partition_error", trace_id=None, error=type(exc).__name__)
                delay = 5
            await asyncio.sleep(delay)

    async def start(self):
        await asyncio.to_thread(self.retry.initialize)
        self.tasks = [asyncio.create_task(fn()) for fn in (self.connect, self.retries, self.partitions)]

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.nc:
            await self.nc.close()


def matches(pattern, subject):
    left, right = pattern.split("."), subject.split(".")
    for i, segment in enumerate(left):
        if segment == ">":
            return i < len(right)
        if i >= len(right) or segment not in ("*", right[i]):
            return False
    return len(left) == len(right)
