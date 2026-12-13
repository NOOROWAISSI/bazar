import unittest
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from unittest.mock import patch

import load_balancer


class LoadBalancerTests(unittest.TestCase):
    def test_round_robin(self):
        balancer = load_balancer.RoundRobin(["http://a", "http://b"])
        self.assertEqual([balancer.next_url() for _ in range(4)],
                         ["http://a", "http://b", "http://a", "http://b"])

    def test_concurrent_selection(self):
        balancer = load_balancer.RoundRobin(["http://a", "http://b"])
        with ThreadPoolExecutor(max_workers=10) as pool:
            urls = list(pool.map(lambda _: balancer.next_url(), range(100)))
        self.assertEqual(Counter(urls), {"http://a": 50, "http://b": 50})

    def test_independent_services_and_fixed_order_primary(self):
        catalog = load_balancer.RoundRobin(["http://c1", "http://c2"])
        order = load_balancer.RoundRobin(["http://o1", "http://o2"])
        with patch.multiple(load_balancer, catalog=catalog, order=order):
            self.assertEqual(load_balancer.next_catalog(), "http://c1")
            self.assertEqual(load_balancer.next_order(), "http://o1")
            self.assertEqual(load_balancer.next_catalog(), "http://c2")
            self.assertEqual(load_balancer.next_order(), "http://o2")
            self.assertEqual(load_balancer.order_primary(), "http://o1")


if __name__ == "__main__":
    unittest.main()
