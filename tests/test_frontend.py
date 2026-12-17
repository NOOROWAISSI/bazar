import threading
import unittest
import json
from io import BytesIO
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

    def test_cached_hit_invalidated_before_acceptance_is_rejected(self):
        frontend.book_cache = BookCache(enabled=True)
        self.assertTrue(frontend.book_cache.store_if_current(1, {'id': 1}, 0))
        entered, release = threading.Event(), threading.Event()
        results = []
        original = frontend.book_cache.lookup
        def paused(item):
            result = original(item)
            entered.set()
            self.assertTrue(release.wait(5))
            return result
        def read():
            with frontend.app.test_client() as client:
                results.append(client.get('/info/1').status_code)
        with patch.object(frontend.book_cache, 'lookup', side_effect=paused):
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


class FrontendRoutingTests(unittest.TestCase):
    def setUp(self):
        self.old_cache = frontend.book_cache
        frontend.book_cache = BookCache()
        self.addCleanup(setattr, frontend, "book_cache", self.old_cache)
        self.client = frontend.app.test_client()

    def test_cache_hit_miss_and_stats(self):
        book = {"id": 1, "title": "Book", "topic": "T", "price": 2.0, "quantity": 3}
        with patch.object(frontend, 'forward_request', side_effect=lambda url: (frontend.jsonify(book), 200)) as forward:
            self.assertEqual(self.client.get('/info/1').get_json(), book)
            self.assertEqual(self.client.get('/info/1').get_json(), book)
            self.assertEqual(forward.call_count, 1)
        self.assertEqual(self.client.get('/cache/stats').get_json()['hits'], 1)
        self.assertEqual(self.client.get('/cache/stats').get_json()['misses'], 1)

    def test_bad_and_failed_responses_are_not_cached(self):
        with patch.object(frontend, 'forward_request', side_effect=lambda url: (frontend.jsonify(id=1), 200)) as forward:
            self.client.get('/info/1')
            self.client.get('/info/1')
            self.assertEqual(forward.call_count, 2)
        with patch.object(frontend, 'forward_request', side_effect=lambda url: (frontend.jsonify(error='down'), 503)) as forward:
            self.assertEqual(self.client.get('/info/1').status_code, 503)
            self.assertEqual(self.client.get('/info/1').status_code, 503)
            self.assertEqual(forward.call_count, 2)

    def test_disabled_cache_and_routing(self):
        frontend.book_cache = BookCache(enabled=False)
        book = {"id": 1, "title": "Book", "topic": "T", "price": 2, "quantity": 3}
        with patch.object(frontend, 'REPLICATED_MODE', True), \
             patch.object(frontend.load_balancer, 'next_catalog', side_effect=['http://c1', 'http://c2']), \
             patch.object(frontend.load_balancer, 'next_order', side_effect=['http://primary', 'http://backup']), \
             patch.object(frontend, 'forward_request', side_effect=lambda *a, **k: (frontend.jsonify(book), 200)) as forward:
            self.client.get('/info/1')
            self.client.get('/info/1')
            self.client.post('/purchase/1')
            self.client.post('/purchase/1')
            self.assertEqual([call.args[0] for call in forward.call_args_list],
                             ['http://c1/query/item/1', 'http://c2/query/item/1',
                              'http://primary/purchase/1', 'http://backup/purchase/1'])

    def test_single_service_compatibility(self):
        with patch.object(frontend, 'REPLICATED_MODE', False), \
             patch.object(frontend, 'forward_request', side_effect=lambda *a, **k: (frontend.jsonify([]), 200)) as forward:
            self.client.get('/search/topic')
            self.client.post('/purchase/1')
            self.assertTrue(forward.call_args_list[0].args[0].startswith(frontend.CATALOG_URL))
            self.assertTrue(forward.call_args_list[1].args[0].startswith(frontend.ORDER_URL))

    def test_purchase_identity_reaches_order_unchanged(self):
        class Response(BytesIO):
            status = 201
        with patch.object(frontend, 'REPLICATED_MODE', True), \
             patch.object(frontend.load_balancer, 'next_order', side_effect=['http://primary', 'http://backup']), \
             patch.object(frontend, 'urlopen', side_effect=lambda *a, **k: Response(b'{"order_id":1}')) as upstream:
            for _ in range(2):
                self.assertEqual(self.client.post('/purchase/1', json={'request_id': '  stable-id  '}).status_code, 201)
            for call, host in zip(upstream.call_args_list, ('primary', 'backup')):
                req = call.args[0]
                self.assertEqual(req.full_url, f'http://{host}/purchase/1')
                self.assertEqual(json.loads(req.data), {'request_id': '  stable-id  '})
                self.assertEqual(req.get_header('Content-type'), 'application/json')

    def test_purchase_body_validation_and_bodyless_compatibility(self):
        with patch.object(frontend, 'urlopen', side_effect=AssertionError('unexpected upstream')):
            for payload in ({}, {'request_id': ''}, {'request_id': ' '}, {'request_id': 3},
                            {'request_id': 'x' * 129}, {'request_id': 'x', 'other': 1}, []):
                self.assertEqual(self.client.post('/purchase/1', json=payload).status_code, 400)
            self.assertEqual(self.client.post('/purchase/1', data='not json', content_type='application/json').status_code, 400)
        class Response(BytesIO):
            status = 201
        with patch.object(frontend, 'REPLICATED_MODE', False), \
                patch.object(frontend, 'urlopen', return_value=Response(b'{}')) as upstream:
            self.assertEqual(self.client.post('/purchase/1').status_code, 201)
            self.assertIsNone(upstream.call_args.args[0].data)

    def test_replicated_bodyless_purchase_has_identity_on_failure(self):
        with patch.object(frontend, 'REPLICATED_MODE', True), \
                patch.object(frontend.load_balancer, 'next_order', return_value='http://backup'), \
                patch.object(frontend, 'urlopen', side_effect=TimeoutError) as upstream:
            result = self.client.post('/purchase/1')
            self.assertEqual(result.status_code, 503)
            sent = json.loads(upstream.call_args.args[0].data)
            self.assertEqual(result.json['request_id'], sent['request_id'])
            self.assertTrue(sent['request_id'])
            upstream.assert_called_once()
