import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import catalog


class CatalogReplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.primary = Path(self.temp.name) / "primary.db"
        self.backup = Path(self.temp.name) / "backup.db"
        for path in (self.primary, self.backup):
            with patch.object(catalog, "DATABASE_PATH", path):
                catalog.initialize_database()
        self.settings = patch.multiple(
            catalog, DATABASE_PATH=self.primary, CATALOG_ROLE="primary",
            CATALOG_PEER_URL="http://127.0.0.1:5003"
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.client = catalog.app.test_client()

    def send_to_backup(self, record):
        # Call the actual backup endpoint using its own temporary database.
        with patch.multiple(catalog, DATABASE_PATH=self.backup, CATALOG_ROLE="backup"):
            with catalog.app.test_client() as client:
                return client.post("/internal/replicate/catalog", json=record).status_code == 200

    def book(self, path):
        with patch.object(catalog, "DATABASE_PATH", path):
            with catalog.app.test_client() as client:
                return client.get("/query/item/1").get_json()

    def update(self, operation_id, **data):
        return self.client.patch("/update/1", json=dict(operation_id=operation_id, **data))

    def test_stock_and_price_are_replicated(self):
        with patch.object(catalog, "replicate_to_backup", side_effect=self.send_to_backup):
            response = self.update("update-1", stock_delta=-1, price=45)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.book(self.primary), self.book(self.backup))
        self.assertEqual(self.book(self.backup)["quantity"], 9)
        self.assertEqual(self.book(self.backup)["price"], 45)

    def test_duplicate_operation_does_not_reduce_stock_twice(self):
        with patch.object(catalog, "replicate_to_backup", side_effect=self.send_to_backup) as send:
            first = self.update("purchase-1", stock_delta=-1)
            second = self.update("purchase-1", stock_delta=-1)
            conflict = self.update("purchase-1", stock_delta=-2)
        self.assertEqual(first.get_json(), second.get_json())
        self.assertEqual(first.status_code, 200)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.book(self.primary)["quantity"], 9)
        self.assertEqual(self.book(self.backup)["quantity"], 9)

    def test_retry_after_lost_backup_response(self):
        def lose_response(record):
            self.assertTrue(self.send_to_backup(record))
            return False

        with patch.object(catalog, "replicate_to_backup", side_effect=lose_response):
            self.assertEqual(self.update("purchase-1", stock_delta=-1).status_code, 503)
            self.assertEqual(self.update("purchase-2", stock_delta=-1).status_code, 503)

        with patch.object(catalog, "replicate_to_backup", side_effect=self.send_to_backup):
            self.assertEqual(self.update("purchase-1", stock_delta=-1).status_code, 200)
            self.assertEqual(self.update("purchase-2", stock_delta=-1).status_code, 200)
        self.assertEqual(self.book(self.primary)["quantity"], 8)
        self.assertEqual(self.book(self.backup)["quantity"], 8)

    def test_backup_rejects_direct_updates(self):
        with patch.multiple(catalog, DATABASE_PATH=self.backup, CATALOG_ROLE="backup"):
            response = self.update("purchase-1", stock_delta=-1)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.book(self.backup)["quantity"], 10)

    def test_primary_requires_operation_id(self):
        response = self.client.patch("/update/1", json={"stock_delta": -1})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.book(self.primary)["quantity"], 10)


    def test_invalidation_failure_leaves_stock_unchanged(self):
        with patch.object(catalog, "notify_cache", return_value=False), \
                patch.object(catalog, "replicate_to_backup") as send:
            self.assertEqual(self.update("pending", stock_delta=-1).status_code, 503)
            self.assertEqual(self.book(self.primary)["quantity"], 10)
            self.assertEqual(self.update("another", stock_delta=-1).status_code, 503)
            send.assert_not_called()

        with patch.object(catalog, "notify_cache", return_value=True), \
                patch.object(catalog, "replicate_to_backup", side_effect=self.send_to_backup):
            self.assertEqual(self.update("pending", stock_delta=-1).status_code, 200)
        self.assertEqual(self.book(self.primary)["quantity"], 9)
        self.assertEqual(self.book(self.backup)["quantity"], 9)

    def test_completion_failure_retries_without_repeating_write(self):
        events = []

        def notify(endpoint, item_id, operation_id):
            events.append(endpoint)
            if endpoint == "/invalidate":
                self.assertEqual(self.book(self.primary)["quantity"], 10)
                return True
            self.assertEqual(self.book(self.primary), self.book(self.backup))
            return False

        with patch.object(catalog, "notify_cache", side_effect=notify), \
                patch.object(catalog, "replicate_to_backup", side_effect=self.send_to_backup):
            self.assertEqual(self.update("pending", stock_delta=-1).status_code, 503)
            self.assertEqual(self.update("another", stock_delta=-1).status_code, 503)
        self.assertEqual(events, ["/invalidate", "/update-complete"])

        with patch.object(catalog, "notify_cache", return_value=True) as callback, \
                patch.object(catalog, "replicate_to_backup") as send:
            self.assertEqual(self.update("pending", stock_delta=-1).status_code, 200)
            callback.assert_called_once_with("/update-complete", 1, "pending")
            send.assert_not_called()
        self.assertEqual(self.book(self.primary)["quantity"], 9)
        self.assertEqual(self.book(self.backup)["quantity"], 9)


if __name__ == "__main__":
    unittest.main()
