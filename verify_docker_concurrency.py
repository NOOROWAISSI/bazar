"""Run an isolated real Waitress/Compose concurrent-purchase regression."""
import json
import os
import socket
import sys
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import requests


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    project = 'bazar-concurrency-' + uuid4().hex[:12]
    env = os.environ.copy()
    ports = set()
    while len(ports) < 5:
        ports.add(free_port())
    for key, port in zip(('FRONTEND_PORT', 'CATALOG_PRIMARY_PORT', 'CATALOG_BACKUP_PORT',
                          'ORDER_PRIMARY_PORT', 'ORDER_BACKUP_PORT'), ports):
        env[key] = str(port)
    base = 'http://127.0.0.1:' + env['FRONTEND_PORT']
    compose = ['docker', 'compose', '-f', 'compose.lab2.yaml', '-p', project]
    def run(*args):
        result = subprocess.run(compose + list(args), env=env, text=True, capture_output=True,
                                timeout=240)
        if result.returncode:
            print(f"Docker Compose failed ({result.returncode}): {' '.join(args)}", flush=True)
            print(result.stdout, flush=True)
            print(result.stderr, flush=True)
            result.check_returncode()
        return result.stdout
    def database(service, path, sql):
        code = 'import json,sqlite3; c=sqlite3.connect(' + repr(path) + '); print(json.dumps(c.execute(' + repr(sql) + ').fetchall()))'
        return json.loads(run('exec', '-T', service, 'python', '-c', code))
    try:
        run('up', '--build', '-d', '--wait', '--wait-timeout', '120')
        assert requests.post(base + '/invalidate', json={'item_id': 1, 'operation_id': 'not-public'}, timeout=5).status_code == 404
        barrier = threading.Barrier(8)
        def purchase(index):
            barrier.wait(timeout=10)
            response = requests.post(base + '/purchase/1', json={'request_id': f'docker-concurrent-{index}'}, timeout=30)
            return response.status_code, response.json(), response.headers.get('X-Order-Ingress')
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(purchase, range(8)))
        elapsed = time.monotonic() - start
        assert elapsed < 30, elapsed
        assert all(status == 201 for status, _, _ in results), results
        ingress = [role for _, _, role in results]
        assert ingress.count('primary') == ingress.count('backup') == 4, ingress
        assert {body['request_id'] for _, body, _ in results} == {f'docker-concurrent-{i}' for i in range(8)}
        assert len({body['order_id'] for _, body, _ in results}) == 8
        public_backup = 'http://127.0.0.1:' + env['ORDER_BACKUP_PORT']
        assert requests.post(public_backup + '/internal/replicate/order', json={}, timeout=5).status_code == 404
        books_a = database('catalog-primary', '/data/catalog.db', 'SELECT * FROM books ORDER BY id')
        books_b = database('catalog-backup', '/data/catalog.db', 'SELECT * FROM books ORDER BY id')
        assert books_a == books_b and books_a[0][-1] == 2, (books_a, books_b)
        orders_a = database('order-primary', '/data/orders.db', 'SELECT * FROM orders ORDER BY id')
        orders_b = database('order-backup', '/data/orders.db', 'SELECT * FROM orders ORDER BY id')
        states = database('order-primary', '/data/orders.db', 'SELECT state, COUNT(*) FROM purchase_requests GROUP BY state')
        assert orders_a == orders_b and len(orders_a) == 8
        assert states == [['completed', 8]], states
        print(json.dumps({'requests': 8, 'statuses': [x[0] for x in results],
                          'elapsed_seconds': round(elapsed, 3), 'primary_ingress': ingress.count('primary'),
                          'backup_ingress': ingress.count('backup'), 'stock_on_both': 2,
                          'orders_on_both': 8, 'purchase_states': states,
                          'public_callback_status': 404}, indent=2))
    finally:
        original_error = sys.exc_info()[0] is not None
        try:
            run('down', '--volumes', '--remove-orphans')
        except (subprocess.SubprocessError, OSError):
            if not original_error:
                raise
            print('Cleanup also failed; preserving the original error.', flush=True)


if __name__ == '__main__':
    main()
