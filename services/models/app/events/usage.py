import asyncio
import json
import time
import uuid
from datetime import UTC, datetime

import nats
import structlog
from redis.exceptions import RedisError

logger = structlog.get_logger()
EVENT = "models.usage.recorded.v1"


class Usage:
    """In-memory aggregates and Redis outbox; flush a batch every five seconds.

    Each event retains the individual schema. The batch is a transport flush,
    never an array substituted for the event's data object.
    """

    def __init__(self, settings, redis, metrics):
        self.settings = settings
        self.redis = redis
        self.metrics = metrics
        self.aggregates = {}
        self.timeline = []
        self.pending = []
        self.nc = None
        self.task = None
        self.lock = asyncio.Lock()

    def record(
        self,
        *,
        model,
        kind,
        user,
        trace_id,
        prompt=0,
        completion=0,
        cached=0,
        items=0,
        ttft=0,
        duration=0,
        fallback=False,
    ):
        now = datetime.now(UTC)
        key = (model, user, now.date().isoformat())
        row = self.aggregates.setdefault(
            key,
            {
                "model": model,
                "user": user,
                "day": key[2],
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "requests": 0,
                "ttft_sum": 0,
            },
        )
        row["prompt_tokens"] += max(0, prompt)
        row["completion_tokens"] += max(0, completion)
        row["requests"] += 1
        row["ttft_sum"] += max(0, ttft)
        self.timeline.append(
            (
                now,
                {
                    "model": model,
                    "user": user,
                    "day": key[2],
                    "prompt_tokens": max(0, prompt),
                    "completion_tokens": max(0, completion),
                    "requests": 1,
                    "ttft_sum": max(0, ttft),
                },
            )
        )
        event_id = str(uuid.uuid4())
        data = {
            "model": model,
            "kind": kind,
            "request_id": event_id,
            "user_id": user,
            "prompt_tokens": max(0, prompt),
            "completion_tokens": max(0, completion),
            "cached_tokens": max(0, cached),
            "items": items,
            "ttft_ms": max(0, int(ttft)),
            "duration_ms": max(0, int(duration)),
            "model_fallback_used": fallback,
            "occurred_at": now.isoformat(),
            "correlation_id": trace_id,
        }
        envelope = {
            "specversion": "1.0",
            "id": event_id,
            "source": "urn:consultant:models",
            "type": EVENT,
            "time": now.isoformat(),
            "datacontenttype": "application/json",
            "data": data,
        }
        self.pending.append({"event": envelope, "attempts": 0, "next_attempt": 0})
        self.metrics.tokens.labels(model, "prompt").inc(max(0, prompt))
        self.metrics.tokens.labels(model, "completion").inc(max(0, completion))

    def query(self, group_by, start=None, end=None):
        grouped = {}
        rows = (
            self.aggregates.values()
            if not (start or end)
            else (
                row
                for timestamp, row in self.timeline
                if (start is None or timestamp >= start) and (end is None or timestamp <= end)
            )
        )
        for row in rows:
            key = row[group_by]
            item = grouped.setdefault(
                key,
                {
                    "model": row["model"] if group_by == "model" else "*",
                    **({group_by: key} if group_by != "model" else {}),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "requests": 0,
                    "ttft_sum": 0,
                },
            )
            for name in ("prompt_tokens", "completion_tokens", "requests", "ttft_sum"):
                item[name] += row[name]
        return {
            "items": [
                {
                    **{k: v for k, v in row.items() if k != "ttft_sum"},
                    "avg_ttft_ms": row["ttft_sum"] / row["requests"],
                }
                for _, row in sorted(grouped.items())
            ]
        }

    async def flush(self):
        async with self.lock:
            # Atomic transfer to Redis before attempting delivery. If Redis is
            # unavailable retain in memory and retry; never silently discard.
            if self.pending:
                batch = self.pending[:]
                try:
                    await self.redis.rpush("models:outbox", *(json.dumps(item) for item in batch))
                except (RedisError, OSError):
                    self.metrics.degraded.labels("outbox").set(1)
                    return
                del self.pending[: len(batch)]
            try:
                # A Redis lock prevents competing service replicas draining the same list.
                async with self.redis.lock("models:outbox:lock", timeout=30, blocking_timeout=0.1):
                    await self.deliver()
            except (RedisError, OSError):
                self.metrics.degraded.labels("outbox").set(1)

    async def deliver(self):
        deadline = time.monotonic() + 10
        for _ in range(1000):
            if time.monotonic() >= deadline:
                return
            raw = await self.redis.lindex("models:outbox", 0)
            if raw is None:
                self.metrics.degraded.labels("outbox").set(0)
                return
            item = json.loads(raw)
            if item["next_attempt"] > time.time():
                return
            try:
                if self.nc is None or self.nc.is_closed:
                    self.nc = await nats.connect(
                        self.settings.nats_url, connect_timeout=1, max_reconnect_attempts=0
                    )
                event = item["event"]
                await self.nc.jetstream().publish(
                    EVENT,
                    json.dumps(event).encode(),
                    timeout=2,
                    headers={"Nats-Msg-Id": event["id"]},
                )
            except Exception:
                item["attempts"] += 1
                self.metrics.degraded.labels("outbox").set(1)
                async with self.redis.pipeline(transaction=True) as pipe:
                    if item["attempts"] >= 5:
                        pipe.rpush("models:usage:dlq", json.dumps(item))
                        pipe.lpop("models:outbox")
                        self.metrics.dlq.inc()
                    else:
                        item["next_attempt"] = time.time() + 2 ** item["attempts"]
                        pipe.lset("models:outbox", 0, json.dumps(item))
                    await pipe.execute()
                return
            await self.redis.lpop("models:outbox")

    async def run(self):
        while True:
            await asyncio.sleep(self.settings.usage_flush_seconds)
            try:
                await self.flush()
            except Exception:
                self.metrics.degraded.labels("outbox").set(1)
                logger.exception("usage_flush_failed")

    async def close(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        try:
            await asyncio.wait_for(self.flush(), timeout=3)
        except (Exception, asyncio.CancelledError):
            logger.warning("usage_shutdown_pending", count=len(self.pending))
        if self.nc and not self.nc.is_closed:
            await self.nc.close()
