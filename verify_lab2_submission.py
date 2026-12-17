"""Run submission experiments against isolated native five-service clusters."""
import csv
import json
import statistics
import sys
import time
from pathlib import Path
from types import MethodType
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'tests'))
import test_five_service_integration as integration
import requests

OUT = ROOT / 'docs/lab2/measurements/submission-raw.csv'
FIELDS = ['configuration', 'scenario', 'iteration', 'status', 'elapsed_ms']


class Cluster:
    def __init__(self, cache=True, callback=True):
        self.cache, self.callback = cache, callback
        self.h = integration.FiveServiceTests('test_real_replicas_cache_and_recovery')
    def __enter__(self):
        original = self.h.start_service
        def start(instance, module, port, settings, ready):
            settings = dict(settings)
            if module == 'frontend': settings['CACHE_ENABLED'] = str(self.cache).lower()
            if module == 'catalog' and settings.get('CATALOG_ROLE') == 'primary' and not self.callback:
                settings['CATALOG_CACHE_URL'] = ''
            return original(module, port, settings, ready)
        self.h.start_service = MethodType(start, self.h)
        try:
            self.h.setUp()
            print('READY: five native services, separate temporary databases', flush=True)
            return self.h
        except BaseException:
            self.h.doCleanups()
            raise
    def __exit__(self, *args): self.h.doCleanups()


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    samples = {}
    with OUT.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        def measure(h, config, scenario, i, method, service, path, **kwargs):
            started = time.perf_counter()
            try:
                response = h.request(method, service, path, **kwargs)
                status = response.status_code
            except requests.RequestException:
                response, status = None, 'network_error'
            elapsed = (time.perf_counter() - started) * 1000
            writer.writerow(dict(configuration=config, scenario=scenario, iteration=i, status=status, elapsed_ms=f'{elapsed:.6f}'))
            file.flush()
            samples.setdefault((config, scenario), []).append((status, elapsed))
            return response

        # Queries and buys: separate fresh clusters and equal request sequences.
        for enabled in (False, True):
            label = 'cache_on' if enabled else 'cache_off'
            with Cluster(cache=enabled) as h:
                for item in range(1, 8):
                    assert h.request('GET', 'fe', f'/info/{item}').status_code == 200
                for i in range(100):
                    item = i % 7 + 1
                    response = measure(h, label, 'query', i + 1, 'GET', 'fe', f'/info/{item}')
                    assert response is not None and response.status_code == 200
                print(label, 'query stats:', h.request('GET', 'fe', '/cache/stats').json(), flush=True)
            with Cluster(cache=enabled) as h:
                for i in range(10):
                    rid = label + '-' + str(i)
                    response = measure(h, label, 'buy', i + 1, 'POST', 'fe', '/purchase/1', json={'request_id': rid})
                    assert response is not None and response.status_code == 201 and response.json()['request_id'] == rid
                    if i == 0: print(label, 'purchase:', response.status_code, response.json(), flush=True)
                a, b = (h.request('GET', s, '/query/item/1').json() for s in ('cp', 'cb'))
                assert a == b and a['quantity'] == 0
                assert h.rows('op', 'SELECT * FROM orders') == h.rows('ob', 'SELECT * FROM orders')
                print(label, 'replica inventory:', a, 'matching orders:', len(h.rows('op', 'SELECT * FROM orders')), flush=True)

        for callbacks in (False, True):
            label = 'callback_on' if callbacks else 'callback_off'
            with Cluster(cache=False, callback=callbacks) as h:
                for i in range(20):
                    response = measure(h, label, 'update', i + 1, 'PATCH', 'cp', '/update/1',
                                       json={'stock_delta': 1 if i % 2 == 0 else -1, 'operation_id': str(uuid4())})
                    assert response is not None and response.status_code == 200
                assert h.rows('cp', 'SELECT * FROM books ORDER BY id') == h.rows('cb', 'SELECT * FROM books ORDER BY id')
                print(label, 'update replication verified', flush=True)

        with Cluster() as h:
            expected = {5: 'How to finish Project 3 on time', 6: 'Why theory classes are so hard.', 7: 'Spring in the Pioneer Valley'}
            for topic in ('distributed systems', 'undergraduate school'):
                from urllib.parse import quote
                response = h.request('GET', 'fe', '/search/' + quote(topic))
                assert response.status_code == 200
                print('SEARCH', topic, response.status_code, response.json(), flush=True)
            for item, title in expected.items():
                response = h.request('GET', 'fe', f'/info/{item}')
                assert response.status_code == 200 and response.json()['title'] == title
                print('NEW BOOK', item, response.status_code, response.json(), flush=True)
            # A real Catalog write invalidates item 1 before each measured miss.
            for i in range(10):
                first = h.request('GET', 'fe', '/info/1'); assert first.status_code == 200
                before = h.request('GET', 'fe', '/cache/stats').json()
                hit = h.request('GET', 'fe', '/info/1'); assert hit.status_code == 200
                after_hit = h.request('GET', 'fe', '/cache/stats').json()
                assert after_hit['hits'] == before['hits'] + 1
                price = 40 + (i % 2)
                update = measure(h, 'consistency', 'update', i + 1, 'PATCH', 'cp', '/update/1',
                                 json={'price': price, 'operation_id': str(uuid4())})
                assert update is not None and update.status_code == 200
                a, b = (h.request('GET', s, '/query/item/1').json() for s in ('cp', 'cb'))
                assert a == b and a['price'] == price
                before_miss = h.request('GET', 'fe', '/cache/stats').json()
                fresh = measure(h, 'consistency', 'post_write_miss', i + 1, 'GET', 'fe', '/info/1')
                assert fresh is not None and fresh.status_code == 200 and fresh.json() == a
                after_miss = h.request('GET', 'fe', '/cache/stats').json()
                assert after_miss['misses'] == before_miss['misses'] + 1
                after = h.request('GET', 'fe', '/info/1'); assert after.status_code == 200 and after.json() == a
                assert h.request('GET', 'fe', '/cache/stats').json()['hits'] == after_miss['hits'] + 1
                print('CONSISTENCY', i+1, 'hit', hit.status_code, 'update', update.status_code,
                      'replicas equal', a == b, 'miss', fresh.status_code, fresh.json(), 'next hit', after.status_code, flush=True)
    print('SUMMARY', flush=True)
    for (config, scenario), rows in samples.items():
        expected_status = 201 if scenario == 'buy' else 200
        good = [t for s, t in rows if s == expected_status]
        print(config, scenario, 'success', len(good), 'failures', len(rows)-len(good),
              'mean_ms', round(statistics.mean(good), 3) if good else None, flush=True)


if __name__ == '__main__': main()
