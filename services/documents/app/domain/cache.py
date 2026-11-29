from collections import OrderedDict
from time import monotonic


class TTLCache:
    """Bounded per-process hints; authorization is always rechecked in SQL."""

    def __init__(self, capacity=256):
        self.entries = OrderedDict()
        self.capacity = capacity

    def get(self, key):
        item = self.entries.get(key)
        if item is None:
            return None
        deadline, value = item
        if deadline <= monotonic():
            del self.entries[key]
            return None
        self.entries.move_to_end(key)
        return value

    def put(self, key, value, ttl):
        self.entries[key] = (monotonic() + ttl, value)
        self.entries.move_to_end(key)
        while len(self.entries) > self.capacity:
            self.entries.popitem(last=False)
