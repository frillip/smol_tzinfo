#!/usr/bin/env python3
"""What must never be answered: a schedule with changes missing, or names the
host has no rules for. zdump is made to fail in the ways that leave its exit
status 0, and the timezone database is installed in each way a host may have
it. The true answers are test_timezone_semantics.py's."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zoneinfo
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from smol_tzinfo import app as tzinfo
from smol_tzinfo.app import ServiceError, TzInfoService, create_app

NOW = int(datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp())
REAL_RUN = subprocess.run
HOST = TzInfoService._tz_root()


def make_service() -> TzInfoService:
    return TzInfoService(db_path="/nonexistent/GeoLite2-City.mmdb", transition_years=5, max_transitions=8)


def build(service: TzInfoService, zone: str) -> dict:
    return service.build_response(zone, "pinned", NOW, lat=None, lon=None, radius_m=None)


def lines(change):
    """zdump's output as a list of lines, put through change."""
    return lambda text: "".join(line + "\n" for line in change(text.splitlines()))


def zdump_says(edit):
    """zdump run as it is, its output then changed by edit. The exit status stays 0."""
    def run(*args, **kwargs):
        result = REAL_RUN(*args, **kwargs)
        result.stdout = edit(result.stdout)
        return result
    return patch.object(tzinfo.subprocess, "run", run)


def year(line: str) -> int:
    return int(line.split(" UT = ")[0].rsplit(" ", 1)[1])


class ZdumpFaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tzinfo.logger.disabled = True
        cls.addClassCleanup(setattr, tzinfo.logger, "disabled", False)
        cls.service = make_service()

    def refused(self, edit, zone="Europe/London"):
        with zdump_says(edit), self.assertRaises(ServiceError) as caught:
            build(self.service, zone)
        self.assertEqual((caught.exception.status, caught.exception.code), (500, "zdump_failed"))

    def test_unchanged_output_is_answered(self):
        with zdump_says(lambda text: text):
            self.assertEqual(len(build(self.service, "Europe/London")["tz"]["next"]), 8)

    def test_no_output(self):
        # What glibc 2.39's zdump gives, with exit status 0, for a file it cannot read.
        self.refused(lambda text: "")

    def test_another_format(self):
        self.refused(lambda text: text.replace(" UT = ", " UTC = "))
        self.refused(lambda text: text.replace("isdst=", "dst="))
        self.refused(lambda text: text.replace(" gmtoff=", " offset="))
        self.refused(lambda text: text.replace(str(HOST), "", 1))

    def test_one_odd_line(self):
        for odd in ("zdump: warning", "/other/file  Sun Mar 28 00:59:59 2027 UT = NULL"):
            for at in (0, 101, -1):
                with self.subTest(odd=odd, at=at):
                    self.refused(lines(lambda all_: all_[:at] + [odd] + all_[at:]))

    def test_one_record_lost(self):
        count = len(self.service._zdump_records("Europe/London", 0, 1 << 32))
        for at in (0, 1, count // 2, count - 1):
            with self.subTest(at=at):
                self.refused(lines(lambda all_: all_[:at] + all_[at + 1:]))

    def test_one_change_lost(self):
        # Both its records, so what is left is still in pairs.
        for wanted in (2027, 2028, 2030):
            for half in (0, 2):
                with self.subTest(year=wanted, half=half):
                    def lose(all_):
                        at = next(i for i, line in enumerate(all_) if year(line) == wanted) + half
                        return all_[:at] + all_[at + 2:]
                    self.refused(lines(lose))

    def test_a_year_lost(self):
        # Spring and autumn together: the states on either side still agree.
        for wanted in (2027, 2029, 2031):
            with self.subTest(year=wanted):
                self.refused(lines(lambda all_: [line for line in all_ if year(line) != wanted]))

    def test_output_cut_short(self):
        for last in (2026, 2027, 2029):
            with self.subTest(last=last):
                self.refused(lines(lambda all_: [line for line in all_ if year(line) <= last]))

    def test_past_changes_lost(self):
        # The state in force would seem to have begun in 1970.
        self.refused(lines(lambda all_: [line for line in all_ if year(line) > 2026]))

    def test_the_state_in_force_begun_on_another_day(self):
        for day in (24, 26):
            with self.subTest(day=day):
                self.refused(lambda text: text.replace("Sun Oct 25 00:59:59 2026 UT", f"Sun Oct {day} 00:59:59 2026 UT")
                             .replace("Sun Oct 25 01:00:00 2026 UT", f"Sun Oct {day} 01:00:00 2026 UT"))

    def test_a_change_just_before_the_end(self):
        # The last second of each state is looked at too, not only the weeks.
        _, tz = self.service._read_zone("Europe/London")
        begun, spring = 1792890000, 1806195600
        with patch.object(tzinfo, "CHECK_STEP_SECONDS", 100 * 604800):
            self.service._check_schedule("Europe/London", tz, NOW, [], [begun], spring)
            with self.assertRaises(ServiceError):
                self.service._check_schedule("Europe/London", tz, NOW, [], [begun], spring + 1)

    def test_wrong_state(self):
        self.refused(lambda text: text.replace("gmtoff=3600", "gmtoff=7200"))
        self.refused(lambda text: text.replace("isdst=1", "isdst=0"))

    def test_another_zones_changes(self):
        # As if the file were replaced between zdump's reading and ours.
        path = str(self.service._tzif_path("Europe/London"))
        other = str(self.service._tzif_path("America/New_York"))
        output = REAL_RUN(["zdump", "-V", "-t", "0,4294967296", other], capture_output=True, text=True,
                          env={**os.environ, "LC_ALL": "C"}).stdout.replace(other, path)
        self.refused(lambda text: output)

    def test_zones_without_changes_are_answered(self):
        for zone in ("Etc/UTC", "Asia/Kathmandu", "Australia/Eucla", "Pacific/Apia", "Asia/Tokyo"):
            with self.subTest(zone=zone):
                tz = build(self.service, zone)["tz"]
                self.assertEqual((tz["next"], tz["horizon_end"]), ([], 4294967295))

    def test_over_http(self):
        with patch.dict(os.environ, {"TZINFO_GEOIP_DB": "/nonexistent", "TZINFO_RATE_PER_HOUR": "0"}):
            app = create_app()
        service, client = app.extensions["smol_tzinfo"], app.test_client()
        service.geoip_ready = lambda: True
        with zdump_says(lambda text: ""):
            response = client.get(tzinfo.API_PATH + "?zone=Europe/London")
            self.assertEqual((response.status_code, response.get_json()["error"]["code"]), (500, "zdump_failed"))
            ready = client.get(tzinfo.READY_PATH)
            self.assertEqual((ready.status_code, ready.get_json()["zdump"]), (503, False))
        # Believed for a minute, then looked at again.
        self.assertEqual(client.get(tzinfo.READY_PATH).status_code, 503)
        service._zdump_checked -= tzinfo.ZDUMP_CHECK_INTERVAL
        self.assertEqual(client.get(tzinfo.READY_PATH).status_code, 200)


class DataVersionTests(unittest.TestCase):
    def test_data_names_what_answered(self):
        class Reader:
            def __init__(self, epoch):
                self.epoch = epoch

            def metadata(self):
                return type("Metadata", (), {"build_epoch": self.epoch})()

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "GeoLite2-City.mmdb"
            service = TzInfoService(str(database), 5, 8, mmdb_check_interval=0)
            self.assertIsNone(build(service, "Etc/UTC")["data"]["geoip"])
            for number, epoch in enumerate((1797000000, 1797300000), 1):
                database.write_bytes(b"x" * number)  # a new size: a new file
                with patch.object(tzinfo.maxminddb, "open_database", lambda _path: Reader(epoch)):
                    self.assertTrue(service.geoip_ready())
                self.assertEqual(build(service, "Etc/UTC")["data"]["geoip"], epoch)

    def test_boundary_data_is_the_package_that_holds_it(self):
        found = {"timezonefinder": "8.3.0", "timezonefinder-data": "1.2026.3"}
        with patch.object(tzinfo, "_package_version", found.get):
            data = build(make_service(), "Etc/UTC")["data"]
        self.assertEqual((data["boundary"], data["boundary_data"]), ("timezonefinder 8.3.0", "1.2026.3"))
        with patch.object(tzinfo, "_package_version", {}.get):  # neither known
            data = build(make_service(), "Etc/UTC")["data"]
        self.assertEqual((data["boundary"], data["boundary_data"]), ("timezonefinder", None))


class DatabaseTests(unittest.TestCase):
    """The database installed in other ways: a small one of our own in TZPATH's place."""

    ZONES = ("Europe/London", "Europe/Paris", "Asia/Kathmandu", "Etc/UTC", "America/New_York")

    def setUp(self):
        tzinfo.logger.disabled = True
        self.addCleanup(setattr, tzinfo.logger, "disabled", False)
        folder = tempfile.TemporaryDirectory(prefix="zone info ")  # with a space: zdump prints the path
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.service = make_service()

    def install(self, name: str, zones=ZONES, release: str | None = "2026f") -> Path:
        root = self.folder / name
        for zone in zones:
            (root / zone).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HOST / zone, root / zone)
        if release is not None:
            (root / "tzdata.zi").write_text(f"# version {release}\n")
        return root

    def use(self, *roots: Path) -> None:
        saved = zoneinfo.TZPATH
        self.addCleanup(zoneinfo.reset_tzpath, saved)
        zoneinfo.reset_tzpath([str(root) for root in roots])
        patcher = patch.object(tzinfo, "TZPATH", tuple(str(root) for root in roots))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_path_with_a_space(self):
        self.use(self.install("a"))
        self.assertEqual(len(build(self.service, "Europe/London")["tz"]["next"]), 8)

    def test_without_the_releases_name(self):
        self.use(self.install("a", release=None))
        for _ in range(2):
            self.assertEqual(self.service.pinned_zone("europe/london"), "Europe/London")
        response = build(self.service, "Europe/London")
        self.assertIsNone(response["data"]["tzdata"])
        self.assertEqual(len(response["tz"]["next"]), 8)

    def test_a_zone_added(self):
        root = self.install("a", release=None)
        self.use(root)
        self.assertRaises(ServiceError, self.service.pinned_zone, "GB")
        shutil.copyfile(HOST / "Europe/London", root / "GB")
        os.utime(root, ns=(1, 1))  # whatever the file system's clock can tell apart
        self.assertEqual(self.service.pinned_zone("gb"), "GB")

    def test_only_the_first_database_is_used(self):
        self.use(self.folder / "absent", self.install("a", release="2026e"),
                 self.install("b", (*self.ZONES, "Asia/Tokyo"), release="2026f"))
        self.assertEqual(build(self.service, "Europe/London")["data"]["tzdata"], "2026e")
        with self.assertRaises(ServiceError) as caught:
            self.service.pinned_zone("Asia/Tokyo")
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "unknown_zone"))

    def test_names_only_the_tzdata_package_has(self):
        # pip's tzdata lists every name, the host only some: Ubuntu without
        # tzdata-legacy. In a process of its own, as packages are cached.
        package = self.folder / "site" / "tzdata"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "zones").write_text("Europe/London\nUS/Pacific\n")
        root = self.install("a")
        code = ("from zoneinfo import available_timezones\n"
                "from smol_tzinfo.app import create_app, API_PATH\n"
                "assert 'US/Pacific' in available_timezones()\n"
                "client = create_app().test_client()\n"
                "for zone in ('US/Pacific', 'Europe/London'):\n"
                "    print(client.get(API_PATH + '?zone=' + zone).status_code)\n")
        path = os.pathsep.join([str(package.parent), *filter(None, sys.path)])
        run = REAL_RUN([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, "PYTHONPATH": path, "PYTHONTZPATH": str(root),
                            "TZINFO_GEOIP_DB": "/nonexistent", "TZINFO_LOG_LEVEL": "CRITICAL"})
        self.assertEqual((run.returncode, run.stdout.split()), (0, ["404", "200"]), run.stderr)

    def test_no_database(self):
        self.use(self.folder / "absent")
        self.assertFalse(self.service.zdump_ready())
        with self.assertRaises(ServiceError) as caught:
            self.service.pinned_zone("Europe/London")
        self.assertEqual((caught.exception.status, caught.exception.code), (500, "timezone_database_error"))

    def replaced_while_read(self, times: int, before_zdump: bool = False):
        """London's file replaced by Paris's just after zdump has read it, or just
        before (when this service already has), the first so many times."""
        root = self.install("a")
        self.use(root)
        runs = []

        def run(*args, **kwargs):
            runs.append(1)
            if not before_zdump:
                result = REAL_RUN(*args, **kwargs)
            if len(runs) <= times:
                new = root / f"new-{len(runs)}"
                shutil.copyfile(HOST / "Europe/Paris", new)
                os.replace(new, root / "Europe/London")
                (root / "tzdata.zi").write_text("# version 2027a\n")
            return REAL_RUN(*args, **kwargs) if before_zdump else result
        return patch.object(tzinfo.subprocess, "run", run)

    def test_replaced_once_while_read(self):
        for before_zdump in (False, True):
            with self.subTest(before_zdump=before_zdump):
                with self.replaced_while_read(1, before_zdump):
                    response = build(self.service, "Europe/London")
                self.assertEqual(response["tz"]["current"][0]["offset"], 3600)
                self.assertEqual(response["tz"]["posix"], "CET-1CEST,M3.5.0,M10.5.0/3")
                self.assertEqual(response["data"]["tzdata"], "2027a")

    def test_replaced_again_and_again(self):
        with self.replaced_while_read(99), self.assertRaises(ServiceError) as caught:
            build(self.service, "Europe/London")
        self.assertEqual((caught.exception.status, caught.exception.code), (500, "timezone_database_error"))


if __name__ == "__main__":
    unittest.main()
