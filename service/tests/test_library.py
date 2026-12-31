#!/usr/bin/env python3
"""The contract test: responses rendered by this service, read by the library as a client reads them.

The library (the portable C reader, schedule and request in ../src) is what a
Smol Clock asks /tzinfo with, and clients in the field cannot be updated with
the service. So every change to the service is checked
here against the C code: the app renders real responses (every zone the host
has, by name; positions; GeoIP; each state of the leap object; more changes
and fewer than a client keeps; errors), and the C reader, built on this host
with the sanitisers, must take each one whole:

- every field as sent, the changes past its room becoming its horizon;
- local time by it right: its offsets against this host's own zoneinfo, about
  monthly to the horizon, and at each change and the second before;
- errors by their code, the rate limit's among them;
- the limits in API.md (Compatibility): keys, nesting and strings within what
  the reader holds.

And the other way: the queries the library makes must be ones the service takes,
and mean what the client meant.

Cut into different pieces each run (the seed), as a network read would. Needs
gcc; skipped without it. SMOL_TZINFO_C_DIR points it at another copy of the
same files (an earlier release's, say, to check that clients in the field still
read this service) instead of ../src.
"""

import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from zoneinfo import ZoneInfo, available_timezones

from smol_tzinfo import app as tzinfo
from smol_tzinfo.app import GeoIPLocation, create_app

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = Path(os.environ.get("SMOL_TZINFO_C_DIR", ROOT / "src")).resolve()
TESTS_C = ROOT / "tests"
SOURCES = ["tzinfo_json.c", "tzinfo_schedule.c", "tzinfo_leap.c", "tzinfo_response.c", "tzinfo_request.c"]
LEAP_FIXTURE = Path(__file__).parent / "fixtures" / "leap-seconds.list"

KEPT = 8                                                # TZINFO_SCHEDULE_CHANGES
FOREVER = 0xFFFFFFFF
SOURCE_NAMES = {"gnss": "GNSS", "geoip": "GeoIP", "pinned": "pinned"}   # tzinfo_source_name
OK, ERROR = "OK", "the server's error"                  # tzinfo_parse_result_name
# The reader's limits: key bytes - 1, depth, text bytes - 1 (tzinfo_json.h),
# and what the client keeps of a zone's name and of data's strings.
KEY_MAX, DEPTH_MAX, TEXT_MAX, ZONE_MAX, DATA_MAX = 15, 5, 63, 47, 31
CALLER = "192.0.2.1"


# Zone and why: each was right by one reading of the rules and wrong by another.
ODD_ZONES = (
    "Europe/London",            # summer time all winter, 1968 to 1971
    "Europe/Dublin",            # negative DST: winter is the exception
    "Africa/Casablanca",        # the same, for Ramadan
    "Asia/Gaza",                # changes to come listed one by one
    "Africa/Windhoek",          # negative DST until 2017
    "Africa/Cairo",             # DST dropped, taken up and dropped again
    "America/Sao_Paulo",        # DST abolished, 2019
    "Asia/Tehran",              # 2022
    "Asia/Amman",               # 2022: DST made permanent
    "Europe/Istanbul",          # 2016: the same
    "Europe/Moscow",            # permanent summer, 2011, then permanent winter, 2014
    "Asia/Almaty",              # a new standard offset, 2024
    "America/Nuuk",             # offset and DST both, 2023
    "Pacific/Apia",             # a day skipped, 30 December 2011
    "America/Caracas",          # half an hour, 2007 and 2016
    "Australia/Lord_Howe",      # DST of half an hour
    "Antarctica/Troll",         # DST of two
    "Asia/Kathmandu", "America/New_York", "Etc/GMT+12", "Etc/GMT-14",
)
DAYS = ((1970, 1, 1), (1971, 10, 30), (1974, 1, 5), (1996, 3, 30), (2007, 12, 8), (2011, 3, 26), (2011, 12, 29),
        (2014, 10, 25), (2016, 9, 6), (2019, 2, 15), (2022, 10, 20), (2024, 2, 28), (2026, 12, 30), (2030, 1, 5),
        (2037, 12, 31), (2038, 1, 19), (2087, 5, 1), (2099, 12, 31), (2106, 2, 6))


def compile_c(out: Path, main: Path, standard: str) -> None:
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no C compiler")
    command = [cc, standard, "-O1", "-g", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-I", str(LIBRARY),
               "-o", str(out), str(main), *(str(LIBRARY / name) for name in SOURCES)]
    sanitisers = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
    built = subprocess.run(command + sanitisers, capture_output=True, text=True)
    if built.returncode != 0 and "san" in built.stderr:  # a host without their libraries
        built = subprocess.run(command, capture_output=True, text=True)
    if built.returncode != 0:
        raise AssertionError(built.stderr)


def limits(value, depth=1):
    """The deepest nesting, longest key and longest string in a decoded document."""
    if isinstance(value, (dict, list)):
        children = value.values() if isinstance(value, dict) else value
        below = [limits(child, depth + 1) for child in children] or [(depth, 0, 0)]
        keys = [len(key) for key in value] if isinstance(value, dict) else []
        return (max(d for d, _, _ in below), max(keys + [k for _, k, _ in below]), max(t for _, _, t in below))
    return depth - 1, 0, len(value) if isinstance(value, str) else len(json.dumps(value))


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        cls.reader = cls.folder / "contract_reader"
        compile_c(cls.reader, TESTS_C / "contract_reader.c", "-std=c11")
        cls.leap_path = cls.folder / "leap-seconds.list"
        shutil.copyfile(LEAP_FIXTURE, cls.leap_path)
        cls.app = cls.make_app()

    @classmethod
    def make_app(cls, **settings):
        environment = {
            "TZINFO_GEOIP_DB": "/nonexistent/GeoLite2-City.mmdb",
            "TZINFO_LEAP_SECONDS": str(cls.leap_path),
            "TZINFO_TRUST_PROXY": "0",
            "TZINFO_RATE_PER_HOUR": "0",
            "TZINFO_LOG_LEVEL": "WARNING",
            **settings,
        }
        with patch.dict(os.environ, environment):
            return create_app()

    def get(self, query: str, status: int = 200, app=None) -> bytes:
        response = (app or self.app).test_client().get(tzinfo.API_PATH + query,
                                                       environ_base={"REMOTE_ADDR": CALLER})
        self.assertEqual(response.status_code, status, (query, response.get_data(as_text=True)))
        return response.get_data()

    def read(self, bodies: list[bytes]) -> list[dict]:
        """Each body as the C reader has it."""
        paths = []
        for index, body in enumerate(bodies):
            paths.append(self.folder / f"response-{index}.json")
            paths[-1].write_bytes(body)
        seed = random.randrange(1, 1 << 30)
        run = subprocess.run([str(self.reader), "read", str(seed), *map(str, paths)],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual((run.returncode, run.stderr), (0, ""), f"seed {seed}")
        read = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual(len(read), len(bodies))
        return read

    def check(self, body: bytes, got: dict) -> dict:
        """What the client has is what was sent. Returns the response, decoded."""
        sent = json.loads(body)
        tz = sent["tz"]
        self.assertEqual((got["result"], got["error_code"], got["valid"]), (OK, "", True), tz["zone"])
        self.assertEqual(got["source"], SOURCE_NAMES[sent["source"]])
        for ours, theirs in (("zone", tz["zone"]), ("posix", tz["posix"]), ("ambiguous", tz["ambiguous"]),
                             ("generated", sent["generated"]), ("refresh", sent["refresh_after"]),
                             ("geoip_mismatch", tz["geoip_mismatch"]), ("geoip_zone", tz.get("geoip_zone", "")),
                             ("tzdata", sent["data"]["tzdata"]), ("boundary", sent["data"]["boundary"])):
            self.assertEqual(got[ours], theirs, (tz["zone"], ours))

        states = [[s["transition_utc"], s["offset"], s["dst_offset"], s["dst"]] for s in tz["current"] + tz["next"]]
        self.assertEqual(len(tz["current"]), 1)
        self.assertEqual(got["entries"], states[:1 + KEPT], tz["zone"])
        horizon = states[1 + KEPT][0] if len(states) > 1 + KEPT else tz["horizon_end"]
        self.assertEqual(got["horizon_end"], horizon, tz["zone"])

        location = sent["location"]
        self.assertEqual(got["location"], location and [round(location["lat"] * 1e7), round(location["lon"] * 1e7),
                                                        location["radius_m"] or 0])
        self.check_leap(sent["leap"], got["leap"], sent["generated"])

        # Local time, as this host has it.
        zone = ZoneInfo(tz["zone"])
        changes = [state[0] for state in got["entries"][1:]]
        for utc, offset, covered, following in got["probes"]:
            self.assertEqual(covered, horizon == FOREVER or utc < horizon)
            self.assertEqual(following, next((change for change in changes if change > utc), None))
            if covered:
                local = datetime.fromtimestamp(utc, timezone.utc).astimezone(zone)
                self.assertEqual(offset, local.utcoffset().total_seconds(), (tz["zone"], utc))
        return sent

    def check_leap(self, sent: dict | None, got: dict, generated: int):
        self.assertEqual(got["present"], sent is not None)
        if sent is None:
            self.assertEqual(got["use"], "none from the server")
            return
        for key in ("file_valid", "hash_valid", "issued", "expires"):
            self.assertEqual(got[key], sent[key] or 0, key)          # null: 0
        self.assertEqual((got.get("dtai"), got.get("since")), (sent["dtai"], sent["since"]))
        self.assertEqual((got.get("next_utc"), got.get("next_dtai")),
                         (sent["next"]["utc"], sent["next"]["dtai"]) if sent["next"] else (None, None))
        usable = (sent["file_valid"] and sent["hash_valid"] and generated < sent["expires"]
                  and sent["dtai"] is not None)                      # none before 1972
        self.assertEqual(got["use"] == "usable", usable, got["use"])
        if usable:
            change = sent["next"]["dtai"] - sent["dtai"] if sent["next"] else 0
            self.assertEqual(got["now"], [sent["dtai"], change, sent["next"]["utc"] if sent["next"] else 0])

    def check_all(self, bodies: list[bytes]) -> list[dict]:
        return [self.check(body, got) for body, got in zip(bodies, self.read(bodies), strict=True)]

    # ---- What the service sends -------------------------------------------

    def test_every_zone(self):
        zones = sorted(available_timezones())
        self.assertGreater(len(zones), 400)
        bodies = [self.get("?zone=" + quote(zone, safe="")) for zone in zones]
        for sent in self.check_all(bodies):
            depth, key, text = limits(sent)
            self.assertTrue(depth <= DEPTH_MAX and key <= KEY_MAX and text <= TEXT_MAX, (depth, key, text))
            self.assertLessEqual(len(sent["tz"]["zone"]), ZONE_MAX)
            self.assertLessEqual(max(len(text) for text in sent["data"].values() if isinstance(text, str)), DATA_MAX)

    def test_other_times(self):
        # As if asked then: zones whose rules changed in an odd way, on days
        # around those changes and at the ends of what 32 bits hold.
        service = self.app.extensions["smol_tzinfo"]
        records = {}                                                 # zdump once a zone, the same for any day
        real = service._zdump_records

        def once(zone, *span):
            if (zone, span) not in records:
                records[zone, span] = real(zone, *span)
            return records[zone, span]

        bodies = []
        with patch.object(service, "_zdump_records", once), self.app.app_context():
            for zone in ODD_ZONES:
                for day in DAYS:
                    now = int(datetime(*day, 12, tzinfo=timezone.utc).timestamp())
                    answer = service.build_response(zone, "pinned", now, lat=None, lon=None, radius_m=None)
                    bodies.append(self.app.json.dumps(answer).encode())
        for sent in self.check_all(bodies):
            self.assertLessEqual(sent["tz"]["current"][0]["transition_utc"], sent["generated"])

    def test_positions(self):
        sent = self.check_all([self.get(query) for query in (
            "?lat=51.18&lon=-1.83&prec=2", "?lat=51.178860&lon=-1.826176&prec=6", "?lat=51&lon=-2&prec=0",
            "?lat=0.00001&lon=-0.00001&prec=5",                      # sent as 1e-05
            "?lat=0&lon=-179.99", "?lat=-90&lon=180")])
        self.assertTrue(sent[3]["tz"]["ambiguous"])                  # open sea
        self.assertEqual({body["source"] for body in sent}, {"gnss"})

    def test_geoip(self):
        service = self.app.extensions["smol_tzinfo"]
        place = GeoIPLocation(51.5, -0.13, 20000, "Europe/London")
        with patch.object(service, "location_from_ip", lambda ip: place):
            london, elsewhere = self.check_all([self.get(""), self.get("?lat=27.71&lon=85.32&prec=2")])
        self.assertEqual(london["source"], "geoip")
        self.assertTrue(elsewhere["tz"]["geoip_mismatch"])
        self.assertEqual(elsewhere["tz"]["geoip_zone"], "Europe/London")
        place = GeoIPLocation(51.5, -0.13, None, None)               # what MaxMind may leave out
        with patch.object(service, "location_from_ip", lambda ip: place):
            self.check_all([self.get("")])

    def test_more_and_fewer_changes(self):
        for sent_at_most in ("1", "7", "8", "9", "20"):
            app = self.make_app(TZINFO_MAX_TRANSITIONS=sent_at_most, TZINFO_TRANSITION_YEARS="12")
            london, _ = self.check_all([self.get(f"?zone={zone}", app=app) for zone in ("Europe/London", "Etc/UTC")])
            self.assertEqual(len(london["tz"]["next"]), int(sent_at_most))

    def test_leap_states(self):
        table = LEAP_FIXTURE.read_text()
        # 2027-07-01, in the file's own epoch (1900). Its hash is then wrong.
        announced = table.replace("\n#h", "\n4023388800 38\n#h", 1)
        self.assertNotEqual(announced, table)
        states = {"no file": None, "announced": announced, "cut short": table[:len(table) // 2]}
        seen = {}
        for name, text in states.items():
            path = self.folder / "other.list"
            path.unlink(missing_ok=True)
            if text is not None:
                path.write_text(text)
            app = self.make_app(TZINFO_LEAP_SECONDS=str(path))
            seen[name] = self.check_all([self.get("?zone=Etc/UTC", app=app)])[0]["leap"]
        self.assertIsNone(seen["no file"])
        self.assertEqual(seen["announced"]["next"], {"utc": 1814400000, "dtai": 38})
        self.assertFalse(seen["announced"]["hash_valid"])
        self.assertFalse(seen["cut short"]["file_valid"])

    def test_announced_leap_second(self):
        # As a good file with one in it would be sent: the client must use it.
        body = json.loads(self.get("?zone=Etc/UTC"))
        for change in (1, -1):
            body["leap"]["next"] = {"utc": 1814400000, "dtai": body["leap"]["dtai"] + change}
            self.check_all([json.dumps(body).encode()])

    def test_errors(self):
        limited = self.make_app(TZINFO_RATE_PER_HOUR="12", TZINFO_RATE_BURST="1")
        self.get("?zone=Etc/UTC", app=limited)
        cases = [(self.get(query, status), code) for query, status, code in (
            ("?lat=91&lon=0", 400, "invalid_lat"), ("?lat=1", 400, "incomplete_coordinates"),
            ("?zone=UTC&lat=1&lon=1", 400, "conflicting_params"), ("?zone=Nowhere/Land", 404, "unknown_zone"),
            ("", 503, "geoip_unavailable"))]
        cases.append((self.get("?zone=Etc/UTC", 429, app=limited), "rate_limited"))
        for (_, code), got in zip(cases, self.read([body for body, _ in cases]), strict=True):
            self.assertEqual((got["result"], got["error_code"], got["valid"], got["entries"]), (ERROR, code, False, []))

    def test_every_error_code_fits(self):
        # TzinfoResponse.error_code is 32 bytes. Every code in the source.
        source = Path(tzinfo.__file__).read_text()
        codes = set(re.findall(r'"([a-z]+(?:_[a-z]+)+)"', source))
        self.assertIn("timezone_database_error", codes)
        self.assertLess(max(map(len, codes)), 32)

    # ---- What the client asks -----------------------------------------------

    def query(self, *arguments) -> str | None:
        run = subprocess.run([str(self.reader), *map(str, arguments)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.stderr, "")
        return run.stdout.strip() if run.returncode == 0 else None

    def test_place_queries(self):
        chosen = random.Random(20261227)
        places = [(511788600, -18261760), (0, 0), (-4, 4), (900000000, 1800000000), (-900000000, -1800000000)]
        places += [(chosen.randint(-900000000, 900000000), chosen.randint(-1800000000, 1800000000)) for _ in range(20)]
        for lat_e7, lon_e7 in places:
            for decimals in range(7):
                query = self.query("place", lat_e7, lon_e7, decimals)
                location = json.loads(self.get(query))["location"]
                half_step = 0.5 * 10 ** (7 - decimals)
                self.assertLessEqual(abs(location["lat"] * 1e7 - lat_e7), half_step + 0.01, query)
                self.assertLessEqual(abs(location["lon"] * 1e7 - lon_e7), half_step + 0.01, query)
                self.assertTrue(query.endswith(f"&prec={decimals}"))

    def test_zone_queries(self):
        for zone in ("Europe/London", "Etc/GMT+12", "Etc/GMT-14", "America/Argentina/ComodRivadavia",
                     "America/Port-au-Prince", "EST5EDT"):
            if zone not in available_timezones():
                continue
            self.assertEqual(json.loads(self.get(self.query("zone", zone)))["tz"]["zone"], zone)
        self.assertIsNone(self.query("zone", "Europe/London&lat=1"))
        # Every zone the host has can be asked for.
        for zone in available_timezones():
            self.assertRegex(zone, r"\A[A-Za-z0-9/_+-]{1,47}\Z")

    # ---- the library's own tests -----------------------------------------------

    def test_library_unit_tests(self):
        if LIBRARY != ROOT / "src":
            self.skipTest("another copy: these unit tests are this one's")
        compile_c(self.folder / "test_core", TESTS_C / "test_core.c", "-std=c99")
        run = subprocess.run([str(self.folder / "test_core")], cwd=TESTS_C, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(" 0 failures", run.stdout)


if __name__ == "__main__":
    unittest.main()
