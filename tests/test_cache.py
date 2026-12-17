import unittest
from concurrent.futures import ThreadPoolExecutor

from cache import BookCache


class CacheTests(unittest.TestCase):
    def test_copy_statistics_evict_and_clear(self):
        cache = BookCache()
        self.assertEqual(cache.lookup(1), (None, 0, False))
        value = {"tags": ["one"]}
        self.assertTrue(cache.store_if_current(1, value, 0))
        value["tags"].append("outside")
        result, _, _ = cache.lookup(1)
        result["tags"].append("caller")
        self.assertEqual(cache.lookup(1)[0], {"tags": ["one"]})
        self.assertEqual(cache.stats()["hit_ratio"], 2 / 3)
        cache.evict(1)
        self.assertIsNone(cache.lookup(1)[0])
        cache.store_if_current(1, value, 0)
        cache.clear()
        self.assertIsNone(cache.lookup(1)[0])

    def test_disabled_cache_keeps_guards(self):
        cache = BookCache(enabled=False)
        self.assertTrue(cache.store_if_current(1, {"id": 1}, 0))
        self.assertIsNone(cache.lookup(1)[0])
        self.assertTrue(cache.invalidate(1, "a"))
        self.assertTrue(cache.lookup(1)[2])
        self.assertFalse(cache.store_if_current(1, {}, 0))
        self.assertTrue(cache.complete(1, "a"))
        self.assertFalse(cache.lookup(1)[2])

    def test_idempotency_conflicts_and_generation(self):
        cache = BookCache()
        self.assertTrue(cache.invalidate(1, "a"))
        self.assertTrue(cache.invalidate(1, "a"))
        self.assertEqual(cache.lookup(1)[1], 1)
        self.assertFalse(cache.invalidate(1, "b"))
        self.assertFalse(cache.invalidate(2, "a"))
        self.assertFalse(cache.complete(1, "b"))
        self.assertTrue(cache.complete(1, "a"))
        self.assertTrue(cache.invalidate(1, "b"))
        self.assertTrue(cache.complete(1, "a"))
        self.assertTrue(cache.lookup(1)[2])
        self.assertFalse(cache.store_if_current(1, {}, 0))

    def test_concurrent_counts(self):
        cache = BookCache()
        cache.store_if_current(1, {"id": 1}, 0)
        with ThreadPoolExecutor(max_workers=10) as pool:
            list(pool.map(cache.lookup, [1] * 100))
        self.assertEqual(cache.stats()["hits"], 100)
