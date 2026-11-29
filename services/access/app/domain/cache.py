import json
import time
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError


class ScopeCache(Protocol):
    async def get(self, subject: str, version: int) -> dict | None: ...
    async def put(self, subject: str, version: int, scope: dict) -> None: ...
    async def close(self) -> None: ...


class MemoryScopeCache:
    """Development only; keys include the authoritative database policy version."""
    def __init__(self):
        self.entries = {}

    async def get(self, subject, version):
        key = (subject, version)
        entry = self.entries.get(key)
        return entry[1] if entry and entry[0] > time.monotonic() else None

    async def put(self, subject, version, scope):
        now = time.monotonic()
        self.entries = {k: v for k, v in self.entries.items() if v[0] > now}
        self.entries[subject, version] = (now + 60, scope)

    async def close(self):
        self.entries.clear()


class RedisScopeCache:
    def __init__(self, url):
        self.redis = Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)

    async def get(self, subject, version):
        try:
            value = await self.redis.get(f"scope:{subject}:{version}")
            return json.loads(value) if value else None
        except (RedisError, ValueError):
            return None  # The authoritative DB remains mandatory even on a cache hit.

    async def put(self, subject, version, scope):
        try:
            await self.redis.set(f"scope:{subject}:{version}", json.dumps(scope), ex=60)
        except RedisError:
            pass  # Safe cache miss on the next request; never bypass the DB.

    async def close(self):
        await self.redis.aclose()
