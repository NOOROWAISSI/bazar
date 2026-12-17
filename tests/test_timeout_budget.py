import os
import subprocess
import sys
import time
import unittest
from types import MethodType
from unittest.mock import patch

import requests
import test_five_service_integration as integration


class TimeoutBudgetTests(unittest.TestCase):
    def test_slow_real_callback_and_catalog_backup_complete(self):
        harness = integration.FiveServiceTests('test_real_replicas_cache_and_recovery')
        original = harness.start_service

        def start(instance, module, port, settings, ready):
            if module != 'catalog' or settings.get('CATALOG_ROLE') != 'primary':
                return original(module, port, settings, ready)
            env = os.environ.copy()
            env.update(settings)
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            # Each actual HTTP hop is slowed below Catalog's five-second limit;
            # together they exceed the old five-second outer timeout.
            code = ('import requests,time; original=requests.post\n'
                    'def delayed(url,*a,**k):\n'
                    ' if url.endswith("/invalidate") or url.endswith("/internal/replicate/catalog"): time.sleep(2.7)\n'
                    ' return original(url,*a,**k)\n'
                    'requests.post=delayed\n'
                    f'import catalog; catalog.app.run(host="127.0.0.1",port={port},threaded=True,use_reloader=False)')
            process = subprocess.Popen([sys.executable, '-B', '-c', code], cwd=integration.ROOT, env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            instance.processes.append(process)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    self.fail('delayed catalog exited')
                try:
                    if requests.get(f'http://127.0.0.1:{port}{ready}', timeout=1).status_code == 200:
                        return process
                except requests.RequestException:
                    pass
                time.sleep(.1)
            self.fail('delayed catalog readiness timed out')

        harness.start_service = MethodType(start, harness)
        try:
            harness.setUp()
            started = time.monotonic()
            response = harness.request('POST', 'fe', '/purchase/1', json={'request_id': 'slow-within-budget'})
            self.assertEqual(response.status_code, 201, response.text)
            self.assertGreater(time.monotonic() - started, 5)
            self.assertEqual(harness.request('GET', 'cp', '/query/item/1').json()['quantity'], 9)
            self.assertEqual(harness.request('GET', 'cp', '/query/item/1').json(),
                             harness.request('GET', 'cb', '/query/item/1').json())
            self.assertEqual(harness.rows('op', 'SELECT * FROM orders'), harness.rows('ob', 'SELECT * FROM orders'))
            self.assertEqual(harness.rows('op', 'SELECT state FROM purchase_requests'), [('completed',)])
        finally:
            harness.doCleanups()

    def test_full_order_queue_rejects_before_processing(self):
        import order
        with patch.object(order, 'PURCHASE_QUEUE_TIMEOUT', .02):
            order.PURCHASE_LOCK.acquire()
            try:
                with order.app.test_client() as client:
                    response = client.post('/purchase/1', json={'request_id': 'busy'})
                self.assertEqual(response.status_code, 503)
                self.assertIn('not started', response.get_json()['error'])
            finally:
                order.PURCHASE_LOCK.release()
