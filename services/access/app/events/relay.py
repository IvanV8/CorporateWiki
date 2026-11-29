import asyncio
import json
from datetime import UTC, datetime, timedelta

import nats
import structlog
from nats.js.api import ConsumerConfig, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError
from prometheus_client import Counter
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import ConsumedEvent, DeadLetter, Outbox

log = structlog.get_logger()
DLQ_TOTAL = Counter("access_event_dlq_total", "Events exhausted after five delivery attempts", ["direction"])
PUBLISHED_TOTAL = Counter("access_outbox_published_total", "Outbox events acknowledged by JetStream")


async def consume_once(session, envelope: dict) -> bool:
    """No document ACL references are stored in this version of the access schema.

    Deletion is therefore a no-op after the transactional inbox insert. Future ACL
    cleanup belongs after this insert and in the SAME caller-owned transaction.
    """
    if envelope.get("specversion") != "1.0" or envelope.get("type") != "documents.deleted.v1":
        raise ValueError("Unsupported event envelope")
    event_id = envelope.get("id")
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("Missing event id")
    result = await session.execute(insert(ConsumedEvent).values(event_id=event_id).on_conflict_do_nothing(
        index_elements=[ConsumedEvent.event_id],
    ).returning(ConsumedEvent.event_id))
    return result.scalar_one_or_none() is not None


async def relay_batch(sessions, publish):
    async with sessions() as session, session.begin():
        events = list((await session.scalars(select(Outbox).where(
            Outbox.published_at.is_(None), Outbox.attempts < 5,
            Outbox.next_attempt_at <= func.now(),
        ).order_by(Outbox.created_at).limit(50).with_for_update(skip_locked=True))).all())
        for event in events:
            try:
                # Stable ID lets JetStream deduplicate a publish repeated after a crash.
                await publish(event.event_type, json.dumps(event.payload).encode(),
                              headers={"Nats-Msg-Id": event.id})
            except Exception as exc:
                event.attempts += 1
                event.next_attempt_at = datetime.now(UTC) + timedelta(seconds=2 ** event.attempts)
                if event.attempts == 5:
                    session.add(DeadLetter(event_id=event.id, payload=event.payload,
                                           error=type(exc).__name__))
                    DLQ_TOTAL.labels("outbox").inc()
                log.warning("outbox_publish_failed", event_id=event.id, trace_id=event.id,
                            attempt=event.attempts,
                            error=type(exc).__name__)
            else:
                event.published_at = datetime.now(UTC)
                PUBLISHED_TOTAL.inc()


async def relay_loop(settings, sessions):
    connection = None
    try:
        while True:
            try:
                if connection is None or connection.is_closed:
                    connection = await nats.connect(settings.nats_url, connect_timeout=2,
                                                    max_reconnect_attempts=5)
                    js = connection.jetstream(timeout=3)
                    try:
                        await js.stream_info("ACCESS_EVENTS")
                    except NotFoundError:
                        await js.add_stream(config=StreamConfig(
                            name="ACCESS_EVENTS", subjects=["access.policy.changed.v1"],
                            storage=StorageType.FILE, retention=RetentionPolicy.LIMITS,
                        ))
                await relay_batch(sessions, js.publish)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("outbox_relay_unavailable", error=type(exc).__name__)
            await asyncio.sleep(settings.relay_interval_seconds)
    finally:
        if connection and not connection.is_closed:
            await connection.close()


async def consumer_loop(settings, sessions):
    connection = None
    try:
        while True:
            try:
                if connection is None or connection.is_closed:
                    connection = await nats.connect(settings.nats_url, connect_timeout=2,
                                                    max_reconnect_attempts=5)
                js = connection.jetstream(timeout=3)

                async def received(message):
                    try:
                        envelope = json.loads(message.data)
                        async with sessions() as session, session.begin():
                            await consume_once(session, envelope)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        attempt = message.metadata.num_delivered
                        if attempt >= 5:
                            event_id = f"inbox:{message.metadata.stream}:{message.metadata.sequence.stream}"
                            async with sessions() as session, session.begin():
                                await session.execute(insert(DeadLetter).values(
                                    event_id=event_id,
                                    payload={"raw": message.data.decode(errors="replace")},
                                    error=type(exc).__name__,
                                ).on_conflict_do_nothing())
                            DLQ_TOTAL.labels("inbox").inc()
                            await message.term()
                        else:
                            await message.nak(delay=2 ** attempt)
                    else:
                        await message.ack()

                subscription = await js.subscribe(
                    "documents.deleted.v1", durable="access-documents-deleted-v1",
                    cb=received, manual_ack=True, config=ConsumerConfig(ack_wait=30),
                )
                # Polling preserves the existing reconnect timing and cancellation behavior.
                while connection.is_connected:  # noqa: ASYNC110
                    await asyncio.sleep(1)
                await subscription.unsubscribe()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("event_consumer_unavailable", error=type(exc).__name__)
            await asyncio.sleep(2)
    finally:
        if connection and not connection.is_closed:
            await connection.close()
