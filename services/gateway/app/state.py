import json
import math
import secrets
import time

from redis.exceptions import RedisError

from app.errors import GatewayError

COOKIE = "__Host-dsh_at"
REFRESH_COOKIE = "__Host-dsh_rt"

BUCKET = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2])/1000000
local old = redis.call('HMGET', KEYS[1], 'tokens', 'time')
local tokens = tonumber(old[1]) or tonumber(ARGV[2])
local last = tonumber(old[2]) or now
 tokens = math.min(tonumber(ARGV[2]), tokens + math.max(0,now-last)*tonumber(ARGV[1]))
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'time', now)
redis.call('EXPIRE', KEYS[1], math.ceil(tonumber(ARGV[2])/tonumber(ARGV[1]))+1)
return {allowed, math.ceil(math.max(0,1-tokens)/tonumber(ARGV[1]))}
"""


class State:
    def __init__(self, redis, settings):
        self.redis, self.settings = redis, settings
        self.local_buckets = {}

    async def get(self, key):
        value = await self.redis.get(key)
        return json.loads(value) if value else None

    async def put(self, key, value, ttl):
        await self.redis.set(key, json.dumps(value), ex=ttl)

    async def session(self, request):
        sid = request.cookies.get(COOKIE)
        value = await self.get(f"session:{sid}") if sid else None
        if not value:
            raise GatewayError(401, "UNAUTHENTICATED")
        return value

    async def create(self, data, response):
        sid, rid = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        data = {**data, "session_id": sid}
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.set(f"session:{sid}", json.dumps(data), ex=self.settings.session_ttl)
            pipe.set(f"refresh:{rid}", json.dumps(data), ex=self.settings.refresh_ttl)
            pipe.set(f"session_refresh:{sid}", rid, ex=self.settings.refresh_ttl)
            await pipe.execute()
        for name, value, ttl in ((COOKIE, sid, self.settings.session_ttl),
                                 (REFRESH_COOKIE, rid, self.settings.refresh_ttl)):
            response.set_cookie(name, value, max_age=ttl, secure=True,
                                httponly=True, samesite="lax", path="/")

    async def revoke(self, data):
        sid = data["session_id"]
        rid = await self.redis.get(f"session_refresh:{sid}")
        if isinstance(rid, bytes):
            rid = rid.decode()
        await self.redis.delete(f"session:{sid}", f"refresh:{rid}",
                                f"session_refresh:{sid}", f"act:{data['sub']}")

    async def limit(self, route, request, sub=""):
        spec = route.get("rate_limit")
        if not spec:
            return
        who = sub if spec["per"] == "user" else (request.client.host if request.client else "unknown")
        key = f"rl:{route['prefix']}:{who}"
        rps, burst = spec["rps"], spec["burst"]
        try:
            allowed, retry = await self.redis.eval(BUCKET, 1, key, rps, burst)
        except RedisError:
            now = time.monotonic()
            rate, cap = max(1, rps / 4), max(1, burst // 4)
            tokens, last = self.local_buckets.get(key, (cap, now))
            tokens = min(cap, tokens + (now - last) * rate)
            allowed = tokens >= 1
            self.local_buckets[key] = (tokens - int(allowed), now)
            retry = math.ceil(1 / rate)
            if len(self.local_buckets) > 10000:
                self.local_buckets = {k: v for k, v in self.local_buckets.items() if now - v[1] < 60}
        if not allowed:
            raise GatewayError(429, "RATE_LIMITED", {"Retry-After": str(max(1, retry))})
