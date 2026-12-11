import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import requests


ROOT = Path(__file__).resolve().parents[1]


def free_ports():
    with socket.socket() as first, socket.socket() as second:
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


class CatalogConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        primary_port, backup_port = free_ports()
        self.primary = f"http://127.0.0.1:{primary_port}"
        self.backup = f"http://127.0.0.1:{backup_port}"
        self.start_server(backup_port, "backup")
        self.start_server(primary_port, "primary")

    def start_server(self, port, role):
        env = dict(os.environ)
        env.update(
            CATALOG_PORT=str(port),
            CATALOG_ROLE=role,
            CATALOG_PEER_URL=self.backup,
            CATALOG_CACHE_URL="",
            CATALOG_DATABASE_PATH=str(Path(self.temp.name) / (role + ".db")),
        )
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "catalog.py")],
            cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_server, process)
        url = f"http://127.0.0.1:{port}/query/item/1"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f"{role} exited before startup")
            try:
                if requests.get(url, timeout=1).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.1)
        self.fail(f"{role} did not start")

    @staticmethod
    def stop_server(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def book(self, url):
        response = requests.get(url + "/query/item/1", timeout=5)
        response.raise_for_status()
        return response.json()

    def update(self, operation_id, **data):
        return requests.patch(
            self.primary + "/update/1",
            json=dict(operation_id=operation_id, **data), timeout=30,
        )

    def concurrent_updates(self, ids):
        barrier = Barrier(len(ids))

        def buy(operation_id):
            barrier.wait(timeout=10)
            return self.update(operation_id, stock_delta=-1).status_code

        with ThreadPoolExecutor(max_workers=len(ids)) as pool:
            return list(pool.map(buy, ids))

    def test_only_one_request_can_buy_last_copy(self):
        self.assertEqual(self.update(str(uuid4()), stock_delta=-9).status_code, 200)
        statuses = self.concurrent_updates([str(uuid4()) for _ in range(8)])
        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(409), 7)
        self.assertEqual(self.book(self.primary), self.book(self.backup))
        self.assertEqual(self.book(self.primary)["quantity"], 0)

    def test_concurrent_duplicate_requests_apply_once(self):
        statuses = self.concurrent_updates(["same-operation"] * 8)
        self.assertEqual(statuses, [200] * 8)
        self.assertEqual(self.book(self.primary), self.book(self.backup))
        self.assertEqual(self.book(self.primary)["quantity"], 9)

    def test_concurrent_stock_and_price_updates(self):
        barrier = Barrier(2)

        def change(data):
            barrier.wait(timeout=10)
            return self.update(str(uuid4()), **data).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(change, [{"stock_delta": -1}, {"price": 45}]))
        self.assertEqual(statuses, [200, 200])
        self.assertEqual(self.book(self.primary), self.book(self.backup))
        self.assertEqual(self.book(self.primary)["quantity"], 9)
        self.assertEqual(self.book(self.primary)["price"], 45)


if __name__ == "__main__":
    unittest.main()
