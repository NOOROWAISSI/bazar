import threading
import unittest
from unittest.mock import patch

import frontend
from cache import BookCache


class FrontendGuardTests(unittest.TestCase):
    def setUp(self):
        self.original_cache = frontend.book_cache
        frontend.book_cache = BookCache(enabled=False)
        self.addCleanup(setattr, frontend, "book_cache", self.original_cache)
        self.client = frontend.app.test_client()

    def post(self, endpoint, operation="a", item=1):
        return self.client.post(endpoint, json={"item_id": item, "operation_id": operation})

    def test_callbacks_guard_even_when_disabled_and_are_idempotent(self):
        self.assertEqual(self.post('/invalidate').status_code, 200)
        self.assertEqual(self.post('/invalidate').status_code, 200)
        self.assertEqual(self.post('/invalidate', 'b').status_code, 409)
        self.assertEqual(self.client.get('/info/1').status_code, 503)
        self.assertEqual(self.post('/update-complete').status_code, 200)
        self.assertEqual(self.post('/invalidate', 'b').status_code, 200)
        self.assertEqual(self.post('/update-complete').status_code, 200)
        self.assertEqual(self.client.get('/info/1').status_code, 503)
        self.assertEqual(self.post('/update-complete', 'b').status_code, 200)
        self.assertEqual(self.post('/update-complete', 'unknown').status_code, 409)
        self.assertEqual(self.client.post('/invalidate', json={"item_id": True, "operation_id": "a"}).status_code, 400)

    def test_delayed_read_crossing_update_is_rejected(self):
        entered, release = threading.Event(), threading.Event()
        results = []
        def delayed(url):
            entered.set()
            self.assertTrue(release.wait(5))
            return frontend.jsonify(id=1), 200
        def read():
            with frontend.app.test_client() as client:
                results.append(client.get('/info/1').status_code)
        with patch.object(frontend, 'forward_request', side_effect=delayed):
            thread = threading.Thread(target=read)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.post('/invalidate').status_code, 200)
                self.assertEqual(self.post('/update-complete').status_code, 200)
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [503])
