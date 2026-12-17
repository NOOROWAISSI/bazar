"""Thread-safe book cache and per-item update coordination."""
from copy import deepcopy
from threading import RLock


class BookCache:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self._lock = RLock()
        self._entries = {}
        self._generations = {}
        self._active = {}
        self._operations = {}
        self.hits = 0
        self.misses = 0

    def lookup(self, item_id):
        """Return (value, generation, guarded), taking a snapshot atomically."""
        with self._lock:
            generation = self._generations.get(item_id, 0)
            if item_id in self._active:
                return None, generation, True
            if self.enabled and item_id in self._entries:
                self.hits += 1
                return deepcopy(self._entries[item_id]), generation, False
            self.misses += 1
            return None, generation, False

    def store_if_current(self, item_id, value, generation):
        """Validate a response and store it only if no update crossed its read."""
        with self._lock:
            if item_id in self._active or self._generations.get(item_id, 0) != generation:
                return False
            if self.enabled:
                self._entries[item_id] = deepcopy(value)
            return True

    def is_current(self, item_id, generation):
        with self._lock:
            return item_id not in self._active and self._generations.get(item_id, 0) == generation

    def evict(self, item_id):
        with self._lock:
            self._entries.pop(item_id, None)

    def clear(self):
        with self._lock:
            self._entries.clear()

    def stats(self):
        with self._lock:
            total = self.hits + self.misses
            return {"enabled": self.enabled, "hits": self.hits, "misses": self.misses,
                    "hit_ratio": self.hits / total if total else 0.0}

    def invalidate(self, item_id, operation_id):
        with self._lock:
            known = self._operations.get(operation_id)
            if known is not None:
                return known[0] == item_id
            if item_id in self._active:
                return False
            self._active[item_id] = operation_id
            self._operations[operation_id] = (item_id, False)
            self._entries.pop(item_id, None)
            self._generations[item_id] = self._generations.get(item_id, 0) + 1
            return True

    def complete(self, item_id, operation_id):
        with self._lock:
            known = self._operations.get(operation_id)
            if known is None or known[0] != item_id:
                return False
            if known[1]:
                return True
            if self._active.get(item_id) != operation_id:
                return False
            self._entries.pop(item_id, None)
            del self._active[item_id]
            self._operations[operation_id] = (item_id, True)
            return True
