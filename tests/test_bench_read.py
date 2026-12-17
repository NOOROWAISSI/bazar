import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import bench_read


class ReadBenchmarkTests(unittest.TestCase):
    def test_summary_nearest_rank(self):
        self.assertEqual(bench_read.summarize(list(range(1, 21)))['p95_ms'], 19)
        self.assertIsNone(bench_read.summarize([]))

    def test_failures_are_recorded_but_excluded(self):
        state = iter([{'enabled': True, 'hits': 0, 'misses': 0},
                      {'enabled': True, 'hits': 0, 'misses': 0},
                      {'enabled': True, 'hits': 1, 'misses': 1}])
        def get(url, timeout):
            if url.endswith('stats'):
                return Mock(json=lambda: next(state))
            if get.calls == 0:
                get.calls += 1
                return Mock(status_code=200)
            raise requests.Timeout()
        get.calls = 0
        with tempfile.TemporaryDirectory() as directory, patch.object(bench_read.requests, 'get', side_effect=get), \
             patch.object(bench_read.requests, 'post') as post:
            path = Path(directory) / 'raw.csv'
            result = bench_read.run('http://frontend', [1], 2, 'cold', 1, path, 'test')
            self.assertEqual((result['successful'], result['failed'], result['hits'], result['misses']), (1, 1, 1, 1))
            self.assertEqual(post.call_count, 4)
            with path.open() as file:
                self.assertEqual([r['status'] for r in csv.DictReader(file)], ['200', 'network_error'])

    def test_warm_requires_enabled(self):
        with patch.object(bench_read.requests, 'get', return_value=Mock(json=lambda: {'enabled': False})):
            with self.assertRaises(ValueError):
                bench_read.run('http://frontend', [1], 1, 'warm', 1, 'unused', 'test')
