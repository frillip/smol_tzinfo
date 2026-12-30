#!/usr/bin/env python3
"""The rate limiter by itself, with a clock of its own: what an address is
allowed, and what a flood of addresses can cost."""

import random
import unittest

from smol_tzinfo.ratelimit import RateLimiter

FULL = 4 * 300.0  # an empty bucket is full again after this long, at 12 an hour


class RateLimiterTests(unittest.TestCase):
    def setUp(self):
        self.limiter = RateLimiter(12, 4)

    def test_burst_then_refill(self):
        self.assertEqual([self.limiter.take("192.0.2.1", 0.0) for _ in range(4)], [0.0] * 4)
        self.assertAlmostEqual(self.limiter.take("192.0.2.1", 0.0), 300.0)
        self.assertAlmostEqual(self.limiter.take("192.0.2.1", 299.0), 1.0)
        self.assertEqual(self.limiter.take("192.0.2.1", 300.1), 0.0)
        self.assertGreater(self.limiter.take("192.0.2.1", 300.1), 0.0)

    def test_an_address_and_its_neighbours(self):
        for _ in range(4):
            self.limiter.take("2001:db8::1", 0.0)
        self.assertGreater(self.limiter.take("2001:db8::ffff", 0.0), 0.0)  # the same /64
        self.assertEqual(self.limiter.take("2001:db8:0:1::1", 0.0), 0.0)
        for _ in range(4):
            self.limiter.take("192.0.2.1", 0.0)
        self.assertGreater(self.limiter.take("::ffff:192.0.2.1", 0.0), 0.0)

    def test_no_limit(self):
        limiter = RateLimiter(0, 4)
        self.assertEqual({limiter.take("192.0.2.1", 0.0) for _ in range(100)}, {0.0})
        self.assertEqual(limiter.buckets, {})

    def test_idle_addresses_are_forgotten(self):
        for index in range(1000):
            self.limiter.take(f"10.0.{index // 256}.{index % 256}", 0.0)
        self.assertEqual(len(self.limiter.buckets), 1000)
        for index in range(1000):
            self.limiter.take("192.0.2.1", FULL + 1 + index)
        self.assertEqual(list(self.limiter.buckets), ["192.0.2.1"])

    def test_forgetting_keeps_up(self):
        # Even when every request is from a new address.
        for index in range(1000):
            self.limiter.take(f"10.0.{index // 256}.{index % 256}", 0.0)
        for index in range(500):
            self.limiter.take(f"10.1.{index // 256}.{index % 256}", FULL + 1)
        self.assertEqual(len(self.limiter.buckets), 500)
        self.assertTrue(all(key.startswith("10.1.") for key in self.limiter.buckets))

    def test_not_forgotten_too_soon(self):
        for _ in range(4):
            self.limiter.take("192.0.2.1", 0.0)
        for index in range(100):
            self.limiter.take(f"10.0.0.{index}", 200.0)
        self.assertGreater(self.limiter.take("192.0.2.1", 200.0), 0.0)

    def test_a_flood_of_addresses(self):
        # Never more than the limit, and what a request looks at does not grow.
        limiter = RateLimiter(12, 4, max_addresses=50)
        for index in range(5000):
            self.assertEqual(limiter.take(f"10.{index >> 16}.{index >> 8 & 255}.{index & 255}", 0.0), 0.0)
            self.assertLessEqual(len(limiter.buckets), 50)
        # An address that keeps asking stays, and stays refused.
        for _ in range(4):
            limiter.take("192.0.2.1", 0.0)
        for index in range(500):
            limiter.take(f"10.200.{index >> 8}.{index & 255}", 0.0)
            if index % 40 == 0:
                self.assertGreater(limiter.take("192.0.2.1", 0.0), 0.0)

    def test_forgetting_changes_no_answer(self):
        # Against one that never forgets, below the limit on addresses.
        class Keeps(RateLimiter):
            def _forget(self, now):
                pass

        chosen = random.Random(20261230)
        keeps, now = Keeps(12, 4), 0.0
        for _ in range(20000):
            now += chosen.expovariate(1 / 20)
            address = f"10.0.0.{chosen.randrange(120)}"
            self.assertAlmostEqual(self.limiter.take(address, now), keeps.take(address, now))
        self.assertLess(len(self.limiter.buckets), len(keeps.buckets))


if __name__ == "__main__":
    unittest.main()
