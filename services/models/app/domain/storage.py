import hashlib
import json
import time

from redis.exceptions import RedisError

from app.domain.errors import GatewayError


class Storage:
    def __init__(self, redis, settings, degraded):
        self.redis = redis
        self.settings = settings
        self.degraded = degraded
        self.local_limits: dict[tuple[str, int], int] = {}

    async def get(self, key: str):
        try:
            value = await self.redis.get(key)
            self.degraded.labels("redis").set(0)
            return json.loads(value) if value is not None else None
        except (RedisError, OSError, ValueError, TypeError):
            self.degraded.labels("redis").set(1)
            return None

    async def put(self, key: str, value, ttl: int):
        try:
            await self.redis.set(key, json.dumps(value, allow_nan=False), ex=ttl)
            self.degraded.labels("redis").set(0)
        except (RedisError, OSError):
            self.degraded.labels("redis").set(1)

    @staticmethod
    def embedding_key(model: str, text: str) -> str:
        digest = hashlib.sha256((model + text).encode()).hexdigest()
        return f"emb:{model}:{digest}"

    async def quota(self, user: str):
        second = int(time.time())
        identity = hashlib.sha256(user.encode()).hexdigest()
        local_key = (identity, second)
        self.local_limits = {key: count for key, count in self.local_limits.items() if key[1] >= second}
        # Track every request locally as well, so a Redis outage cannot reset a quota.
        self.local_limits[local_key] = self.local_limits.get(local_key, 0) + 1
        try:
            count = await self.redis.eval(
                "local n=redis.call('INCR',KEYS[1]); "
                "if n==1 then redis.call('EXPIRE',KEYS[1],2) end; return n",
                1, f"rl:{identity}:{second}",
            )
            self.degraded.labels("redis").set(0)
        except (RedisError, OSError):
            self.degraded.labels("redis").set(1)
            count = self.local_limits[local_key]
        if count > self.settings.rate_limit_rps:
            raise GatewayError(429, "RATE_LIMIT_EXCEEDED", "User request quota exceeded", 1)
