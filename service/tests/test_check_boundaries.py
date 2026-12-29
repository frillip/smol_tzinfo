#!/usr/bin/env python3
"""What the boundary updater believes of a new boundary release."""

import unittest
from unittest.mock import patch

from smol_tzinfo import check_boundaries
from smol_tzinfo.app import TzInfoService


class Finder:
    """The installed one, with some answers and names changed."""

    def __init__(self, real, answers=(), names=()):
        self.real = real
        self.answers = dict(answers)
        self.timezone_names = [*real.timezone_names, *names]

    def timezone_at(self, lat, lng):
        zone = self.real.timezone_at(lat=lat, lng=lng)
        return self.answers.get(zone, zone)


class CheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = TzInfoService("/nonexistent", 5, 8)

    def problems(self, **changes):
        with patch.object(self.service, "timezone_finder", Finder(self.service.timezone_finder, **changes)):
            return check_boundaries.problems(self.service)

    def test_the_installed_one_is_usable(self):
        self.assertEqual(self.problems(), [])

    def test_a_zone_the_host_does_not_have(self):
        found = self.problems(names=["Mars/Base"])
        self.assertEqual(len(found), 1)
        self.assertIn("Mars/Base", found[0])

    def test_a_place_moved(self):
        self.assertIn("Europe/Paris, not Europe/London",
                      self.problems(answers={"Europe/London": "Europe/Paris"})[0])

    def test_a_place_lost(self):
        self.assertEqual(len(self.problems(answers={"Asia/Tokyo": None})), 1)


if __name__ == "__main__":
    unittest.main()
