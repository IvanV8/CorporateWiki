from app.domain.cache import MemoryScopeCache


async def test_policy_version_makes_old_cache_unreadable():
    cache = MemoryScopeCache()
    await cache.put("alice", 1, {"spaces": ["hr"]})
    assert await cache.get("alice", 1) == {"spaces": ["hr"]}
    assert await cache.get("alice", 2) is None
    await cache.close()
    assert await cache.get("alice", 1) is None
