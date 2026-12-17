import os
from threading import Lock


class RoundRobin:
    def __init__(self, urls):
        self.urls = [url.strip().rstrip("/") for url in urls if url.strip()]
        if not self.urls:
            raise ValueError("At least one service URL is required")
        self.index = 0
        self.lock = Lock()

    def next_url(self):
        with self.lock:
            url = self.urls[self.index]
            self.index = (self.index + 1) % len(self.urls)
            return url


catalog = RoundRobin(os.getenv(
    "CATALOG_URLS", "http://127.0.0.1:5001,http://127.0.0.1:5003"
).split(","))
order = RoundRobin(os.getenv(
    "ORDER_URLS", "http://127.0.0.1:5002,http://127.0.0.1:5004"
).split(","))


def next_catalog():
    return catalog.next_url()


def next_order():
    # Both Order replicas accept ingress; backup forwards writes to primary.
    return order.next_url()


def order_primary():
    return order.urls[0]
