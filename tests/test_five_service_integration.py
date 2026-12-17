"""Real five-process integration with temporary storage and controlled read proxies."""
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class FiveServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.processes = []
        self.addCleanup(self.stop_all)
        self.ports = {}
        while len(self.ports) < 7:
            port = free_port()
            self.ports[port] = port
        cp, cb, op, ob, fe, p1, p2 = self.ports
        self.urls = {name: f'http://127.0.0.1:{port}' for name, port in
                     zip(('cp', 'cb', 'op', 'ob', 'fe'), (cp, cb, op, ob, fe))}
        self.paths = {name: str(Path(self.temp.name) / (name + '.db')) for name in ('cp', 'cb', 'op', 'ob')}
        self.seen = []
        self.delay = threading.Event()
        self.delayed = threading.Event()
        self.release = threading.Event()
        self.proxies = []
        for port, target in ((p1, self.urls['cp']), (p2, self.urls['cb'])):
            self.start_proxy(port, target)
        self.start_service('catalog', cb, {'CATALOG_ROLE': 'backup', 'CATALOG_DATABASE_PATH': self.paths['cb']}, '/query/item/1')
        self.start_service('catalog', cp, {'CATALOG_ROLE': 'primary', 'CATALOG_DATABASE_PATH': self.paths['cp'],
                           'CATALOG_PEER_URL': self.urls['cb'], 'CATALOG_CACHE_URL': self.urls['fe']}, '/query/item/1')
        self.backup_env = {'ORDER_ROLE': 'backup', 'ORDER_DATABASE_PATH': self.paths['ob'],
                           'ORDER_PRIMARY_URL': self.urls['op']}
        self.backup_port = ob
        self.backup = self.start_service('order', ob, self.backup_env, '/health')
        self.primary_order = self.start_service('order', op, {'ORDER_ROLE': 'primary', 'ORDER_DATABASE_PATH': self.paths['op'],
                           'ORDER_PEER_URL': self.urls['ob'], 'CATALOG_URL': self.urls['cp']}, '/health')
        self.frontend_env = {'REPLICATED_MODE': 'true', 'CACHE_ENABLED': 'true',
                             'CATALOG_URLS': f'http://127.0.0.1:{p1},http://127.0.0.1:{p2}',
                             'ORDER_URLS': self.urls['op'] + ',' + self.urls['ob']}
        self.frontend_port = fe
        self.frontend = self.start_service('frontend', fe, self.frontend_env, '/cache/stats')

    def start_proxy(self, port, target):
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                response = requests.get(target + self.path, timeout=5)
                owner.seen.append((target, self.path))
                if self.path == '/query/item/6' and owner.delay.is_set():
                    owner.delay.clear()
                    owner.delayed.set()
                    owner.release.wait(5)
                self.send_response(response.status_code)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(response.content)
        server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.proxies.append(server)

    def start_service(self, module, port, settings, ready):
        env = os.environ.copy()
        for key in ('CATALOG_ROLE', 'ORDER_ROLE', 'CATALOG_PEER_URL', 'ORDER_PEER_URL', 'CATALOG_CACHE_URL', 'ORDER_PRIMARY_URL',
                    'ORDER_REPLICATION_INTERNAL_ONLY'):
            env.pop(key, None)
        env.update(settings)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        code = f'import {module}; {module}.app.run(host="127.0.0.1", port={port}, threaded=True, use_reloader=False)'
        process = subprocess.Popen([sys.executable, '-B', '-c', code], cwd=ROOT, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes.append(process)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f'{module} exited during startup')
            try:
                if requests.get(f'http://127.0.0.1:{port}{ready}', timeout=1).status_code == 200:
                    return process
            except requests.RequestException:
                pass
            time.sleep(.1)
        self.fail(f'{module} failed readiness')

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def stop_all(self):
        self.release.set()
        for process in reversed(self.processes):
            self.stop(process)
        for proxy in self.proxies:
            proxy.shutdown()
            proxy.server_close()

    def request(self, method, service, path, **kwargs):
        return requests.request(method, self.urls[service] + path, timeout=20, **kwargs)

    def rows(self, name, query):
        with closing(sqlite3.connect(self.paths[name])) as db:
            return db.execute(query).fetchall()

    def test_order_ingress_and_primary_unavailable(self):
        for i, role in enumerate(("primary", "backup", "primary", "backup")):
            result = self.request("POST", "fe", "/purchase/1", json={"request_id": f"balanced-{i}"})
            self.assertEqual(result.status_code, 201, result.text)
            self.assertEqual(result.headers.get("X-Order-Ingress"), role)
        self.assertEqual(self.rows("op", "SELECT * FROM orders"), self.rows("ob", "SELECT * FROM orders"))
        self.assertEqual(len(self.rows("ob", "SELECT * FROM orders")), 4)
        self.assertEqual(self.rows("ob", "SELECT * FROM purchase_requests"), [])
        self.assertEqual(self.request("GET", "cp", "/query/item/1").json()["quantity"], 6)
        # Stop only the primary. Backup must not become a second writer.
        self.stop(self.primary_order)
        result = self.request("POST", "ob", "/purchase/1", json={"request_id": "primary-down"})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["request_id"], "primary-down")
        self.assertEqual(len(self.rows("ob", "SELECT * FROM orders")), 4)
        self.assertEqual(self.request("GET", "cb", "/query/item/1").json()["quantity"], 6)

    def test_real_replicas_cache_and_recovery(self):
        # Readiness is checked for all five in setUp. Verify both supported topics.
        books = []
        for topic in ('distributed systems', 'undergraduate school'):
            response = self.request('GET', 'fe', '/search/' + quote(topic))
            self.assertEqual(response.status_code, 200)
            books.extend(response.json())
        self.assertEqual({b['id'] for b in books}, set(range(1, 8)))
        self.assertEqual(len(books), 7)

        self.seen.clear()
        for item in (1, 2, 1):
            self.assertEqual(self.request('GET', 'fe', f'/info/{item}').status_code, 200)
        self.assertEqual([x[0] for x in self.seen], [self.urls['cp'], self.urls['cb']])
        stats = self.request('GET', 'fe', '/cache/stats').json()
        self.assertEqual((stats['hits'], stats['misses']), (1, 2))
        self.assertAlmostEqual(stats['hit_ratio'], 1 / 3)

        update = self.request('PATCH', 'cp', '/update/1', json={'price': 41, 'operation_id': 'integration-price'})
        self.assertEqual(update.status_code, 200)
        a = self.request('GET', 'cp', '/query/item/1').json()
        b = self.request('GET', 'cb', '/query/item/1').json()
        self.assertEqual(a, b)
        self.assertEqual(a['price'], 41)
        self.assertEqual(self.request('GET', 'fe', '/info/1').json(), a)
        self.assertEqual(self.request('GET', 'fe', '/cache/stats').json()['misses'], 3)

        self.assertEqual(self.request('POST', 'fe', '/invalidate', json={'item_id': 3, 'operation_id': 'guard'}).status_code, 200)
        self.assertEqual(self.request('GET', 'fe', '/info/3').status_code, 503)
        self.assertEqual(self.request('POST', 'fe', '/update-complete', json={'item_id': 3, 'operation_id': 'guard'}).status_code, 200)

        self.delay.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.request, 'GET', 'fe', '/info/6')
            try:
                self.assertTrue(self.delayed.wait(5))
                self.assertEqual(self.request('PATCH', 'cp', '/update/6', json={'price': 44, 'operation_id': 'delay-update'}).status_code, 200)
            finally:
                self.release.set()
            self.assertEqual(future.result(timeout=10).status_code, 503)
        self.assertEqual(self.request('GET', 'fe', '/info/6').json()['price'], 44)

        purchase = self.request('POST', 'fe', '/purchase/1', json={'request_id': 'stable-purchase'})
        self.assertEqual(purchase.status_code, 201)
        self.assertEqual(purchase.json()['request_id'], 'stable-purchase')
        self.assertEqual(purchase.headers.get('X-Order-Ingress'), 'primary')
        repeated = self.request('POST', 'fe', '/purchase/1', json={'request_id': 'stable-purchase'})
        self.assertEqual(repeated.status_code, 201)
        self.assertEqual(repeated.headers.get('X-Order-Ingress'), 'backup')
        self.assertEqual(repeated.json(), purchase.json())
        self.assertEqual(self.request('GET', 'cp', '/query/item/1').json()['quantity'], 9)
        self.assertEqual(self.request('GET', 'cb', '/query/item/1').json()['quantity'], 9)
        self.assertEqual(self.rows('op', 'SELECT * FROM orders'), self.rows('ob', 'SELECT * FROM orders'))
        direct = self.request('POST', 'ob', '/purchase/1', json={'request_id': 'stable-purchase'})
        self.assertEqual(direct.status_code, 201)
        self.assertEqual(direct.headers.get('X-Order-Ingress'), 'backup')
        self.assertEqual(direct.json(), purchase.json())
        self.assertEqual(self.rows('ob', 'SELECT * FROM purchase_requests'), [])

        self.assertEqual(self.request('PATCH', 'cp', '/update/2', json={'stock_delta': -8, 'operation_id': 'stock-two'}).status_code, 200)
        def buy(i):
            return self.request('POST', 'fe', '/purchase/2', json={'request_id': f'concurrent-{i}'}).status_code
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(buy, range(6)))
        self.assertEqual(statuses.count(201), 2)
        self.assertEqual(statuses.count(409), 4)
        self.assertEqual(self.request('GET', 'cp', '/query/item/2').json()['quantity'], 0)
        self.assertEqual(self.request('GET', 'cp', '/query/item/2').json(), self.request('GET', 'cb', '/query/item/2').json())

        self.stop(self.backup)
        failure = self.request('POST', 'fe', '/purchase/3', json={'request_id': 'recover-order'})
        self.assertEqual(failure.status_code, 503)
        self.backup = self.start_service('order', self.backup_port, self.backup_env, '/health')
        recovered = self.request('POST', 'fe', '/purchase/3', json={'request_id': 'recover-order'})
        self.assertEqual(recovered.status_code, 201)
        self.assertEqual(self.request('GET', 'cp', '/query/item/3').json()['quantity'], 9)
        self.assertEqual(self.request('GET', 'cp', '/query/item/3').json(), self.request('GET', 'cb', '/query/item/3').json())
        self.assertEqual(self.rows('op', 'SELECT * FROM orders'), self.rows('ob', 'SELECT * FROM orders'))
        self.assertEqual(len(self.rows('op', 'SELECT * FROM orders')), 4)
        self.assertEqual(self.rows('cp', 'SELECT * FROM books ORDER BY id'),
                         self.rows('cb', 'SELECT * FROM books ORDER BY id'))
        stats = self.request('GET', 'fe', '/cache/stats').json()
        self.assertEqual((stats['hits'], stats['misses']), (1, 5))
        self.assertAlmostEqual(stats['hit_ratio'], 1 / 6)

        self.stop(self.frontend)
        self.frontend_env['CACHE_ENABLED'] = 'false'
        self.frontend = self.start_service('frontend', self.frontend_port, self.frontend_env, '/cache/stats')
        self.assertEqual(self.request('POST', 'fe', '/invalidate', json={'item_id': 4, 'operation_id': 'disabled-guard'}).status_code, 200)
        self.assertEqual(self.request('GET', 'fe', '/info/4').status_code, 503)
        self.assertEqual(self.request('POST', 'fe', '/update-complete', json={'item_id': 4, 'operation_id': 'disabled-guard'}).status_code, 200)
        for _ in range(2):
            self.assertEqual(self.request('GET', 'fe', '/info/4').status_code, 200)
        stats = self.request('GET', 'fe', '/cache/stats').json()
        self.assertEqual((stats['enabled'], stats['hits'], stats['misses'], stats['hit_ratio']), (False, 0, 2, 0))
