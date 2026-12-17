import unittest
from unittest.mock import patch, Mock

import order
import requests


class OrderForwardingTests(unittest.TestCase):
    def setUp(self):
        settings = patch.multiple(order, ORDER_ROLE="backup", ORDER_PRIMARY_URL="http://primary:5002")
        settings.start()
        self.addCleanup(settings.stop)
        self.client = order.app.test_client()

    def test_preserves_identity_and_status(self):
        response = Mock(status_code=409)
        response.json.return_value = {"error": "Insufficient stock", "request_id": "stable"}
        with patch.object(order.requests, "post", return_value=response) as send, \
                patch.object(order, "execute_purchase") as execute:
            result = self.client.post("/purchase/1", json={"request_id": "stable"})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json, response.json.return_value)
            self.assertEqual(result.headers["X-Order-Ingress"], "backup")
            send.assert_called_once_with("http://primary:5002/purchase/1",
                                         json={"request_id": "stable"},
                                         timeout=order.ORDER_FORWARD_TIMEOUT,
                                         allow_redirects=False)
            execute.assert_not_called()

    def test_timeout_is_not_retried_or_executed_locally(self):
        with patch.object(order.requests, "post", side_effect=requests.Timeout) as send, \
                patch.object(order, "execute_purchase") as execute:
            result = self.client.post("/purchase/1", json={"request_id": "stable"})
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json["request_id"], "stable")
            send.assert_called_once()
            execute.assert_not_called()

    def test_invalid_payload_is_not_forwarded(self):
        with patch.object(order.requests, "post") as send:
            self.assertEqual(self.client.post("/purchase/1", json={"request_id": ""}).status_code, 400)
            send.assert_not_called()

    def test_missing_primary_configuration_rejects_write(self):
        with patch.object(order, "ORDER_PRIMARY_URL", ""), patch.object(order.requests, "post") as send:
            self.assertEqual(self.client.post("/purchase/1", json={"request_id": "stable"}).status_code, 403)
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
