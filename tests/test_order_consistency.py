import importlib
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import requests


class OrderConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"ORDER_DATABASE_PATH": str(Path(self.temp.name) / "orders.db"),
                                           "ORDER_ROLE": "primary", "ORDER_PEER_URL": "http://backup"})
        self.env.start()
        self.addCleanup(self.env.stop)
        import order
        self.order = importlib.reload(order)
        self.client = self.order.app.test_client()
        self.get = patch.object(self.order.requests, "get", return_value=Mock(status_code=200, json=lambda: {"title": "Book", "price": 5})).start()
        self.patch = patch.object(self.order.requests, "patch", return_value=Mock(status_code=200, json=lambda: {})).start()
        self.replication = patch.object(self.order, "replicate_to_backup", return_value=True).start()
        self.addCleanup(patch.stopall)

    def buy(self, rid="one", item=1):
        with self.order.app.test_client() as client:
            return client.post(f"/purchase/{item}", json={"request_id": rid})

    def test_duplicate_conflict_and_restart(self):
        first = self.buy()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.get_json(), self.buy().get_json())
        self.assertEqual(self.buy(item=2).status_code, 409)
        self.order = importlib.reload(self.order)
        self.assertEqual(first.get_json(), self.buy().get_json())
        self.assertEqual(self.patch.call_count, 1)
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 1)

    def test_concurrent_duplicates(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.buy(), range(8)))
        self.assertTrue(all(r.status_code == 201 for r in results))
        self.assertEqual(len({r.get_json()["order_id"] for r in results}), 1)
        self.assertEqual(self.patch.call_count, 1)

    def test_replication_failure_and_recovery(self):
        self.replication.return_value = False
        self.assertEqual(self.buy().status_code, 503)
        self.assertEqual(self.buy("two").status_code, 503)
        self.replication.return_value = True
        self.assertEqual(self.buy().status_code, 201)
        self.assertEqual(self.patch.call_count, 1)
        self.assertEqual(self.buy("two").status_code, 201)
        self.assertEqual(self.patch.call_count, 2)
        decrement_ids = [call.kwargs["json"]["operation_id"] for call in self.patch.call_args_list]
        self.assertNotEqual(decrement_ids[0], decrement_ids[1])
        self.assertTrue(all(call.kwargs["json"]["stock_delta"] == -1
                            for call in self.patch.call_args_list))

    def test_ambiguous_outcome_preserves_operation_and_never_retries(self):
        self.patch.side_effect = requests.Timeout()
        first = self.buy()
        second = self.buy()
        newer = self.buy("new-request")
        self.assertEqual(first.status_code, 503)
        self.assertEqual(second.status_code, 503)
        self.assertEqual(newer.status_code, 503)
        self.assertEqual(first.get_json()["operation_id"], second.get_json()["operation_id"])
        self.assertEqual(first.get_json()["request_id"], "one")
        self.assertEqual(self.patch.call_args.kwargs["json"]["operation_id"], first.get_json()["operation_id"])
        self.assertEqual(self.patch.call_count, 1)

    def test_reservation_price_is_saved_and_replicated(self):
        self.patch.return_value = Mock(status_code=200, json=lambda: {"price": 7.5})
        result = self.buy()
        self.assertEqual(result.status_code, 201)
        self.assertEqual(self.replication.call_args.args[0]["price"], 7.5)
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            self.assertEqual(db.execute("SELECT price FROM orders").fetchone()[0], 7.5)

    def test_malformed_reservation_remains_unresolved_without_retry(self):
        cases = [
            Mock(status_code=200, json=lambda: []),
            Mock(status_code=200, json=lambda: None),
            Mock(status_code=200, json=Mock(side_effect=ValueError("invalid JSON"))),
            Mock(status_code=200, json=lambda: {"price": "7.5"}),
            Mock(status_code=200, json=lambda: {"price": -1}),
            Mock(status_code=200, json=lambda: {"price": float("nan")}),
            Mock(status_code=200, json=lambda: {"price": 10 ** 400}),
            Mock(status_code=200, json=lambda: {"price": True}),
        ]
        for index, response in enumerate(cases):
            with self.subTest(index=index):
                # Each malformed response leaves a deliberately unresolved purchase.
                # Give every case its own database so that the primary guard does
                # not prevent the next case from reaching the Catalog response.
                self.order.DATABASE_PATH = Path(self.temp.name) / f"malformed-{index}.db"
                self.order.initialize_database()
                self.patch.reset_mock()
                self.replication.reset_mock()
                self.patch.return_value = response
                request_id = f"malformed-{index}"
                first = self.buy(request_id)
                repeat = self.buy(request_id)
                self.assertEqual(first.status_code, 502)
                self.assertEqual(repeat.status_code, 503)
                self.assertEqual(first.get_json()["request_id"], request_id)
                self.assertEqual(first.get_json()["operation_id"], repeat.get_json()["operation_id"])
                self.assertEqual(first.get_json()["compensation_id"], repeat.get_json()["compensation_id"])
                self.patch.assert_called_once()
                self.assertEqual(self.patch.call_args.kwargs["json"]["stock_delta"], -1)
                self.replication.assert_not_called()
                with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
                    row = db.execute(
                        "SELECT operation_id, compensation_id, state, order_id FROM purchase_requests WHERE request_id=?",
                        (request_id,),
                    ).fetchone()
                    self.assertEqual(row, (first.get_json()["operation_id"], first.get_json()["compensation_id"], "started", None))
                    self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)

    def test_reservation_object_without_price_uses_query_price(self):
        self.patch.return_value = Mock(status_code=200, json=lambda: {"quantity": 9})
        self.assertEqual(self.buy().status_code, 201)
        self.assertEqual(self.replication.call_args.args[0]["price"], 5)

    def test_ambiguous_http_response_remains_unresolved(self):
        self.patch.return_value = Mock(status_code=503)
        first = self.buy()
        self.assertEqual(first.status_code, 502)
        self.assertEqual(self.buy().status_code, 503)
        self.assertEqual(self.patch.call_count, 1)
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            self.assertEqual(db.execute("SELECT state FROM purchase_requests").fetchone()[0], "started")

    def test_order_and_state_roll_back_together(self):
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            with db:
                db.execute("""CREATE TRIGGER fail_state BEFORE UPDATE OF state ON purchase_requests
                    WHEN NEW.state = 'replication_pending'
                    BEGIN SELECT RAISE(ABORT, 'test state failure'); END""")
        result = self.buy()
        self.assertEqual(result.status_code, 500)
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT state FROM purchase_requests").fetchone()[0], "failed")
        self.assertEqual([call.kwargs["json"]["stock_delta"] for call in self.patch.call_args_list], [-1, 1])

    def test_compensation_has_distinct_persisted_id(self):
        real_connect = self.order.sqlite3.connect
        def connect(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.execute("CREATE TRIGGER IF NOT EXISTS fail_order BEFORE INSERT ON orders BEGIN SELECT RAISE(ABORT, 'test'); END")
            return db
        with patch.object(self.order.sqlite3, "connect", side_effect=connect):
            result = self.buy()
        self.assertEqual(result.status_code, 500)
        payloads = [call.kwargs["json"] for call in self.patch.call_args_list]
        self.assertEqual([p["stock_delta"] for p in payloads], [-1, 1])
        self.assertNotEqual(payloads[0]["operation_id"], payloads[1]["operation_id"])
        self.assertEqual(payloads[1]["operation_id"], result.get_json()["compensation_id"])
        with closing(sqlite3.connect(self.order.DATABASE_PATH)) as db:
            stored = db.execute(
                "SELECT operation_id, compensation_id, state FROM purchase_requests WHERE request_id='one'"
            ).fetchone()
        self.assertEqual(stored, (payloads[0]["operation_id"], payloads[1]["operation_id"], "failed"))
        self.assertEqual(self.buy().status_code, 500)
        self.assertEqual(self.patch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
