#!/usr/bin/env python3
"""SmolTzinfo web service: timezone information for clocks and embedded devices.

Public endpoint:
    GET /smol/tzinfo/api/v1/tzinfo
    GET /smol/tzinfo/api/v1/tzinfo?lat=<latitude>&lon=<longitude>&prec=<0-6>
    GET /smol/tzinfo/api/v1/tzinfo?zone=<IANA zone>
    GET /smol/tzinfo/api/v1/health
    GET /smol/tzinfo/api/v1/ready

The service converts either supplied coordinates or GeoIP-derived coordinates
into an IANA timezone, then converts IANA/tzdata rules into the deliberately
small embedded protocol of API.md.

Protocol semantics:
    effective UTC offset = offset + (dst_offset if dst else 0)

``offset`` and ``dst_offset`` therefore remain distinct.  ``current`` contains
the state currently in force and the UTC epoch at which that state most
recently became effective.  ``next`` contains future state transitions.

Run it as ONE Gunicorn worker, without threads: the per-address rate limit
lives in this process, and replacing the GeoIP database closes the old one,
which a lookup in another thread could still be using.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import math
import os
import re
import shutil
import subprocess
import time as monotonic_time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import TZPATH, ZoneInfo, available_timezones

import maxminddb
from flask import Flask, jsonify, request
from timezonefinder import TimezoneFinder
from werkzeug.exceptions import HTTPException

from .ratelimit import RateLimiter


API_PREFIX = "/smol/tzinfo/api/v1"
API_PATH = f"{API_PREFIX}/tzinfo"
HEALTH_PATH = f"{API_PREFIX}/health"
READY_PATH = f"{API_PREFIX}/ready"

PROTOCOL_VERSION = 1
UNIX_EPOCH = 0
UINT32_MAX = 4294967295
DEFAULT_DB_PATH = "GeoLite2-City.mmdb"
DEFAULT_TRANSITION_YEARS = 5
DEFAULT_MAX_TRANSITIONS = 8
DEFAULT_VALIDITY_SECONDS = 7 * 24 * 60 * 60
DEFAULT_MMDB_CHECK_INTERVAL = 60
DEFAULT_RATE_PER_HOUR = 12          # per address (IPv6: per /64), as SmolAssist
DEFAULT_RATE_BURST = 4
DEFAULT_LEAP_SECONDS_PATH = "/usr/share/zoneinfo/leap-seconds.list"
NTP_UNIX_EPOCH_DELTA = 2208988800
EARTH_RADIUS_M = 6371008.8
MAX_TRANSITION_YEARS = 20
MAX_TRANSITIONS = 40

# How often the schedule is held against zoneinfo between its changes. The
# shortest real spell of time is a Ramadan without DST, about a month.
CHECK_STEP_SECONDS = 7 * 24 * 60 * 60
# How long /ready believes its last look at a whole schedule.
ZDUMP_CHECK_INTERVAL = 60
# A zone every tzdata has, with changes still to come: a schedule without
# them is a broken one.
PROBE_ZONE = "Europe/London"

# zdump -V output produced by tzcode/glibc, after the file's name. utc_date is
# explicitly UTC.
ZDUMP_RE = re.compile(
    r"^\s+"
    r"(?P<utc_date>\w{3} \w{3}\s+\d{1,2} \d{2}:\d{2}:\d{2} \d{4}) UT = "
    r"(?P<local_date>\w{3} \w{3}\s+\d{1,2} \d{2}:\d{2}:\d{2} \d{4}) "
    r"(?P<abbr>\S+) isdst=(?P<isdst>[01]) gmtoff=(?P<gmtoff>-?\d+)$"
)


def make_logger() -> logging.Logger:
    """Create the journald-facing application logger."""
    log = logging.getLogger("smol_tzinfo")
    if log.handlers:
        return log

    level_name = os.getenv("TZINFO_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    log.addHandler(stream)
    log.setLevel(level)
    return log


logger = make_logger()


class ServiceError(Exception):
    """Expected client/service error that can be rendered as JSON."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TimezoneState:
    """Timezone state currently in force.

    transition_utc is the UTC epoch at which this state most recently became
    effective.  A value of 0 means no transition at or after the Unix epoch
    could be established (for example Etc/UTC or a zone whose last change was
    before 1970).
    """

    transition_utc: int
    offset: int
    dst_offset: int
    dst: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "dst": self.dst,
            "dst_offset": self.dst_offset,
            "transition_utc": self.transition_utc,
            "offset": self.offset,
        }


@dataclass(frozen=True)
class Transition:
    """Timezone state that becomes effective at transition_utc."""

    transition_utc: int
    offset: int
    dst_offset: int
    dst: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "dst": self.dst,
            "dst_offset": self.dst_offset,
            "transition_utc": self.transition_utc,
            "offset": self.offset,
        }


@dataclass(frozen=True)
class GeoIPLocation:
    lat: float
    lon: float
    radius_m: int | None
    zone: str | None


@dataclass(frozen=True)
class LeapSecondData:
    """Immutable parsed file; active DTAI is selected at request time."""

    issued: int | None
    expires: int | None
    entries: tuple[tuple[int, int], ...]
    file_valid: bool
    hash_valid: bool

    def state(self, epoch: int) -> dict[str, Any]:
        # Invalid ordering must not enter a binary search. The flags still
        # describe the actual file, and a client must not use invalid data.
        entries = sorted(self.entries) if not self.file_valid else self.entries
        index = bisect_right(entries, (epoch, float("inf"))) - 1
        current = entries[index] if index >= 0 else None
        following = entries[index + 1] if index + 1 < len(entries) else None
        return {
            "dtai": current[1] if current else None,
            "expires": self.expires,
            "file_valid": self.file_valid,
            "hash_valid": self.hash_valid,
            "issued": self.issued,
            "next": {"utc": following[0], "dtai": following[1]} if following else None,
            "since": current[0] if current else None,
        }


class LeapSecondTable:
    """Parse and cache tzdata's NTP leap-seconds.list, including its SHA-1.

    A changed file replaces the cached snapshot even when invalid. An unreadable
    file returns None, rather than presenting stale data as the installed file.
    Expiry is separate from structural and checksum validity.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self._signature: tuple[int, ...] | None = None
        self._data: LeapSecondData | None = None
        self._lock = Lock()
        self._unavailable_logged = False

    @staticmethod
    def _file_signature(stat: os.stat_result) -> tuple[int, ...]:
        return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)

    @staticmethod
    def _parse(text: str) -> LeapSecondData:
        issued = expires = None
        issued_text = expires_text = None
        expected_hash = None
        entries: list[tuple[int, int]] = []
        hash_fields: list[str] = []
        seen: set[str] = set()
        malformed = False
        hash_input_valid = True

        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if re.match(r"^#[$@h](?:\s|$)", line):
                marker = line[:2]
                fields = line[2:].split("#", 1)[0].split()
                if marker in seen:
                    malformed = True
                    hash_input_valid = False
                seen.add(marker)
                if marker == "#h":
                    if len(fields) == 5 and all(re.fullmatch(r"[0-9a-fA-F]{1,8}", word) for word in fields):
                        # The published file may omit leading zeros in each word.
                        expected_hash = "".join(word.lower().zfill(8) for word in fields)
                    else:
                        malformed = True
                    continue
                if len(fields) != 1 or not re.fullmatch(r"[0-9]+", fields[0]):
                    malformed = True
                    hash_input_valid = False
                    continue
                if marker == "#$":
                    issued_text = fields[0]
                    issued = int(issued_text) - NTP_UNIX_EPOCH_DELTA
                else:
                    expires_text = fields[0]
                    expires = int(expires_text) - NTP_UNIX_EPOCH_DELTA
                continue
            if line.startswith("#"):
                continue
            fields = line.split("#", 1)[0].split()
            if (len(fields) != 2 or not re.fullmatch(r"[0-9]+", fields[0])
                    or not re.fullmatch(r"[0-9]+", fields[1])):
                malformed = True
                hash_input_valid = False
                continue
            ntp_epoch, dtai = map(int, fields)
            entries.append((ntp_epoch - NTP_UNIX_EPOCH_DELTA, dtai))
            hash_fields.extend((str(ntp_epoch), str(dtai)))

        file_valid = (
            not malformed and issued is not None and expires is not None
            and expected_hash is not None and bool(entries)
            and all(epoch % 86400 == 0 for epoch, _ in entries)
            and all(b[0] > a[0] and abs(b[1] - a[1]) == 1
                    for a, b in zip(entries, entries[1:]))
        )
        hash_valid = False
        if (hash_input_valid and issued_text is not None and expires_text is not None
                and expected_hash is not None):
            hash_string = issued_text + expires_text + "".join(hash_fields)
            hash_valid = hashlib.sha1(hash_string.encode("ascii")).hexdigest() == expected_hash
        return LeapSecondData(issued, expires, tuple(entries), file_valid, hash_valid)

    def _reload_if_changed(self) -> LeapSecondData | None:
        with self._lock:
            try:
                signature = self._file_signature(self.path.stat())
                if signature == self._signature:
                    return self._data
                with self.path.open("rb") as stream:
                    before = self._file_signature(os.fstat(stream.fileno()))
                    raw = stream.read()
                    after = self._file_signature(os.fstat(stream.fileno()))
                if before != after or after != self._file_signature(self.path.stat()):
                    raise OSError("leap-second file changed during read")
            except OSError as exc:
                if not self._unavailable_logged:
                    logger.warning("Leap-second data unavailable at %s: %s", self.path, exc)
                self._unavailable_logged = True
                self._signature = None
                self._data = None
                return None

            try:
                data = self._parse(raw.decode("ascii"))
            except (UnicodeError, ValueError, OverflowError):
                # A readable but malformed file is different from a missing file.
                data = LeapSecondData(None, None, (), False, False)
            self._signature = after
            self._data = data
            self._unavailable_logged = False
            logger.log(logging.INFO if data.file_valid and data.hash_valid else logging.WARNING,
                       "Loaded leap-second data: %s file_valid=%s hash_valid=%s",
                       self.path, data.file_valid, data.hash_valid)
            return data

    def state(self, epoch: int) -> dict[str, Any] | None:
        data = self._reload_if_changed()
        return data.state(epoch) if data is not None else None

    def ready(self, epoch: int) -> bool:
        state = self.state(epoch)
        return bool(state and state["file_valid"] and state["hash_valid"]
                    and state["dtai"] is not None and state["expires"] is not None
                    and epoch < state["expires"])


def _package_version(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


class TzInfoService:
    def __init__(
        self,
        db_path: str,
        transition_years: int,
        max_transitions: int,
        mmdb_check_interval: int = DEFAULT_MMDB_CHECK_INTERVAL,
        leap_seconds_path: str = DEFAULT_LEAP_SECONDS_PATH,
    ):
        self.db_path = Path(db_path)
        self.transition_years = transition_years
        self.max_transitions = max_transitions
        self.mmdb_check_interval = max(0, mmdb_check_interval)
        self.timezone_finder = TimezoneFinder(in_memory=True)
        self.boundary_version = " ".join(filter(None, ("timezonefinder", _package_version("timezonefinder"))))
        # The boundaries themselves: a package of their own since 8.3. Before
        # that they came inside the code's: None.
        self.boundary_data = _package_version("timezonefinder-data")
        self.leap_seconds = LeapSecondTable(leap_seconds_path)

        self.geoip_reader: maxminddb.Reader | None = None
        self._geoip_signature: tuple[int, int, int] | None = None
        self._last_mmdb_check = 0.0
        self.geoip_build: int | None = None
        self._zone_names_key: tuple | None = None
        self._zone_names_cache: dict[str, str] = {}
        self._zdump_checked: float | None = None
        self._zdump_ok = False

        if not shutil.which("zdump"):
            raise RuntimeError("zdump executable was not found in PATH")

        self._reload_geoip_if_changed(force=True)

    def close(self) -> None:
        if self.geoip_reader is not None:
            self.geoip_reader.close()
            self.geoip_reader = None
        self._geoip_signature = None

    def _mmdb_signature(self) -> tuple[int, int, int] | None:
        try:
            stat = self.db_path.stat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("Unable to stat GeoIP database %s: %s", self.db_path, exc)
            return None
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def _reload_geoip_if_changed(self, force: bool = False) -> None:
        """Open a newly installed MMDB without disrupting a known-good reader."""
        now = monotonic_time.monotonic()
        if not force and now - self._last_mmdb_check < self.mmdb_check_interval:
            return
        self._last_mmdb_check = now

        signature = self._mmdb_signature()
        if signature == self._geoip_signature:
            return

        if signature is None:
            if self.geoip_reader is None:
                logger.warning(
                    "GeoIP database not found at %s; coordinate queries remain available",
                    self.db_path,
                )
            else:
                logger.warning(
                    "GeoIP database %s disappeared; retaining currently open database",
                    self.db_path,
                )
            return

        try:
            new_reader = maxminddb.open_database(str(self.db_path))
        except Exception as exc:
            logger.error(
                "Unable to open replacement GeoIP database %s; retaining current database: %s",
                self.db_path,
                exc,
            )
            return

        old_reader = self.geoip_reader
        self.geoip_reader = new_reader
        self._geoip_signature = signature
        self.geoip_build = int(new_reader.metadata().build_epoch)
        if old_reader is not None:
            old_reader.close()
        logger.info("Loaded GeoIP database: %s", self.db_path)

    def geoip_ready(self) -> bool:
        self._reload_geoip_if_changed()
        return self.geoip_reader is not None

    def timezone_from_coordinates(self, lat: float, lon: float) -> str:
        zone = self.timezone_finder.timezone_at(lat=lat, lng=lon)
        if zone is None:
            raise ServiceError(
                422,
                "timezone_not_found",
                "No IANA timezone could be resolved for the supplied coordinates",
            )
        return zone

    def location_from_ip(self, ip_text: str) -> GeoIPLocation:
        self._reload_geoip_if_changed()
        if self.geoip_reader is None:
            raise ServiceError(
                503,
                "geoip_unavailable",
                "GeoIP lookup is unavailable because the GeoLite2 City database is not loaded",
            )

        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise ServiceError(400, "invalid_client_ip", "Client IP address is invalid") from exc

        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified:
            raise ServiceError(
                422,
                "geoip_unresolvable",
                "Client IP address is not publicly geolocatable",
            )

        try:
            data = self.geoip_reader.get(str(ip))
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("Unable to query GeoIP database: %s", exc)
            raise ServiceError(503, "geoip_unavailable", "GeoIP lookup is unavailable") from exc
        if not data or "location" not in data:
            raise ServiceError(404, "geoip_not_found", "No GeoIP location data was found for the client IP")

        location = data["location"]
        lat = location.get("latitude")
        lon = location.get("longitude")
        if lat is None or lon is None:
            raise ServiceError(404, "geoip_not_found", "GeoIP record does not contain coordinates")

        accuracy_km = location.get("accuracy_radius")
        radius_m = None if accuracy_km is None else int(accuracy_km * 1000)
        return GeoIPLocation(float(lat), float(lon), radius_m, location.get("time_zone"))

    def coordinates_from_ip(self, ip_text: str) -> tuple[float, float]:
        location = self.location_from_ip(ip_text)
        return location.lat, location.lon

    def optional_geoip_location(self, ip_text: str) -> GeoIPLocation | None:
        """GNSS remains authoritative even when the caller cannot be geolocated."""
        try:
            return self.location_from_ip(ip_text)
        except ServiceError:
            return None

    def _read_zone(self, zone_name: str) -> tuple[bytes, ZoneInfo]:
        """The zone's TZif file as it is now, and zoneinfo's reading of those bytes.

        Never ZoneInfo(name): that may be an old copy after a tzdata update, or
        the tzdata package's instead of the host's.
        """
        path = self._tzif_path(zone_name)
        try:
            raw = path.read_bytes()
            return raw, ZoneInfo.from_file(BytesIO(raw), key=zone_name)
        except (OSError, ValueError) as exc:
            raise ServiceError(500, "timezone_database_error", f"Unable to read TZif: {zone_name}") from exc

    def _zoneinfo_state(self, zone_name: str, epoch: int, tz: ZoneInfo | None = None) -> tuple[int, int, bool]:
        """Return (effective_offset, active_dst_delta, dst_active)."""
        if tz is None:
            _, tz = self._read_zone(zone_name)

        local = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(tz)
        effective_delta = local.utcoffset()
        dst_delta = local.dst()
        if effective_delta is None:
            raise ServiceError(500, "timezone_database_error", "Timezone returned no UTC offset")

        effective = int(effective_delta.total_seconds())
        active_dst_delta = int(dst_delta.total_seconds()) if dst_delta is not None else 0
        return effective, active_dst_delta, active_dst_delta != 0

    @staticmethod
    def _parse_zdump(output: str, path: str) -> list[dict[str, Any]]:
        """Parse zdump records without host-local-time dependence.

        A line that is not a record is an error, never skipped: a schedule
        without it could look whole.
        """
        records: list[dict[str, Any]] = []
        for raw_line in output.splitlines():
            line = raw_line.rstrip()
            if not line:
                continue
            match = ZDUMP_RE.match(line[len(path):]) if line.startswith(path) else None
            if not match:
                logger.error("zdump line not understood: %r", line)
                raise ServiceError(500, "zdump_failed", "Timezone transition lookup was not understood")
            utc_dt = datetime.strptime(
                match.group("utc_date"), "%a %b %d %H:%M:%S %Y"
            ).replace(tzinfo=timezone.utc)
            records.append(
                {
                    "transition_utc": int(utc_dt.timestamp()),
                    "isdst": bool(int(match.group("isdst"))),
                    "gmtoff": int(match.group("gmtoff")),
                }
            )
        return records

    def _zdump_records(self, zone_name: str, start_epoch: int, end_epoch: int) -> list[dict[str, Any]]:
        path = str(self._tzif_path(zone_name))
        try:
            result = subprocess.run(
                ["zdump", "-V", "-t", f"{start_epoch},{end_epoch}", path],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
                env={**os.environ, "LC_ALL": "C"},
            )
        except subprocess.TimeoutExpired as exc:
            raise ServiceError(504, "zdump_timeout", "Timezone transition lookup timed out") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "").strip()
            logger.error("zdump failed for %s: %s", zone_name, detail)
            raise ServiceError(500, "zdump_failed", "Timezone transition lookup failed") from exc
        except OSError as exc:
            logger.exception("Unable to execute zdump")
            raise ServiceError(500, "zdump_failed", "Unable to execute timezone transition lookup") from exc
        return self._parse_zdump(result.stdout, path)

    @staticmethod
    def _boundary_pairs(records: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """zdump's records two by two: the second before a change, and the change."""
        boundaries: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if len(records) % 2 != 0:
            raise ServiceError(500, "zdump_failed", "Timezone transition lookup was incomplete")
        for before, after in zip(records[::2], records[1::2]):
            if after["transition_utc"] != before["transition_utc"] + 1:
                raise ServiceError(500, "zdump_failed", "Timezone transition lookup was incomplete")
            if before["gmtoff"] == after["gmtoff"] and before["isdst"] == after["isdst"]:
                continue
            boundaries.append((before, after))
        return boundaries

    @staticmethod
    def _dst_adjustment_from_pair(before: dict[str, Any], after: dict[str, Any]) -> int | None:
        """Return the seasonal adjustment represented by a DST toggle pair."""
        if before["isdst"] == after["isdst"]:
            return None
        if after["isdst"]:
            return after["gmtoff"] - before["gmtoff"]
        return before["gmtoff"] - after["gmtoff"]

    def _state_components(
        self,
        zone_name: str,
        epoch: int,
        boundary_pairs: list[tuple[dict[str, Any], dict[str, Any]]],
        tz: ZoneInfo | None = None,
    ) -> tuple[int, int, bool]:
        """Return protocol (base offset, DST adjustment, DST active) at epoch."""
        effective, active_delta, dst_active = self._zoneinfo_state(zone_name, epoch, tz)
        if dst_active:
            return effective - active_delta, active_delta, True

        # When DST is inactive, zoneinfo.dst() is zero. Report the amount DST
        # will next apply: that of the next DST toggle after epoch. With none,
        # DST has been abolished (Eucla, Apia, Fiji) and the amount is 0, not
        # whatever the last toggle decades ago used.
        for before, after in boundary_pairs:
            if after["transition_utc"] <= epoch:
                continue
            adjustment = self._dst_adjustment_from_pair(before, after)
            if adjustment is not None:
                return effective, adjustment, False
        return effective, 0, False

    @staticmethod
    def _tz_root() -> Path:
        """The host's timezone database: the first folder in TZPATH that holds one.

        Everything comes from it and only it: the names, the rules, zdump's
        input, the version. Not from a second folder, nor the tzdata package,
        whose release may differ and which zdump cannot read.
        """
        for root in TZPATH:
            if (Path(root) / PROBE_ZONE).is_file():
                return Path(root)
        raise ServiceError(500, "timezone_database_error", "No timezone database on this host")

    @classmethod
    def _tzif_path(cls, zone_name: str) -> Path:
        """The zone's TZif file, used for the schedule and the POSIX footer alike."""
        if zone_name.startswith("/") or any(part in ("", ".", "..") for part in zone_name.split("/")):
            raise ServiceError(500, "timezone_database_error", "Invalid IANA timezone identifier")
        path = cls._tz_root() / zone_name
        if path.is_file():
            return path
        raise ServiceError(500, "timezone_database_error", f"IANA timezone is unavailable: {zone_name}")

    def same_zone(self, a: str, b: str) -> bool:
        """True when two names are one zone: equal, or links to one TZif file."""
        if a == b:
            return True
        try:
            return self._tzif_path(a).samefile(self._tzif_path(b))
        except (ServiceError, OSError):
            return False

    @staticmethod
    def _tzif_posix(raw: bytes) -> str:
        """TZif v2+ ends with newline, POSIX TZ string, newline."""
        if raw[:4] != b"TZif":
            raise ServiceError(500, "timezone_database_error", "Invalid TZif file")
        if raw[4:5] not in (b"2", b"3", b"4"):
            return ""
        try:
            _, footer, trailing = raw.rsplit(b"\n", 2)
            if trailing:
                raise ValueError("Missing final newline")
            return footer.decode("ascii")
        except (ValueError, UnicodeError) as exc:
            raise ServiceError(500, "timezone_database_error", "Invalid TZif POSIX footer") from exc

    @classmethod
    def _tzdata_version(cls) -> str | None:
        """The release tzdata.zi names, or None: a host may lack the file."""
        try:
            with (cls._tz_root() / "tzdata.zi").open(encoding="ascii") as stream:
                first_line = stream.readline().strip()
        except (OSError, UnicodeError):
            return None
        match = re.fullmatch(r"# version (\S+)(?:\s.*)?", first_line)
        return match.group(1) if match else None

    def _database_signature(self, zone_name: str) -> tuple:
        """Changes when the zone's file or the release's name is replaced."""
        signature: list[tuple[int, ...] | None] = []
        for path in (self._tzif_path(zone_name), self._tz_root() / "tzdata.zi"):
            try:
                stat = path.stat()
                signature.append((stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size))
            except OSError:
                signature.append(None)
        return tuple(signature)

    def _check_schedule(self, zone_name: str, tz: ZoneInfo, now_epoch: int,
                        boundaries: list[tuple[dict[str, Any], dict[str, Any]]],
                        starts: list[int], horizon_end: int) -> None:
        """Hold zdump's changes against zoneinfo, which read the same file by itself.

        TRUST: zdump exits 0 and prints nothing for a file it cannot read, and
        a schedule with a change missing looks as good as a whole one to every
        client. So: each change to come is one, in zoneinfo's eyes too, and
        between starts nothing else happens. A change missed must be shorter
        than CHECK_STEP_SECONDS to pass.

        starts: the epoch each state of the answer began, the current one first.
        """
        def state(epoch: int) -> tuple[int, bool]:
            effective, _delta, active = self._zoneinfo_state(zone_name, epoch, tz)
            return effective, active

        def fail(epoch: int, what: str) -> None:
            logger.error("zdump and zoneinfo disagree on %s at %d: %s", zone_name, epoch, what)
            raise ServiceError(500, "zdump_failed", "Timezone transitions could not be verified")

        for pair in boundaries:
            if pair[1]["transition_utc"] <= now_epoch:
                continue
            for record in pair:
                if (record["gmtoff"], record["isdst"]) != state(record["transition_utc"]):
                    fail(record["transition_utc"], "the state")
        for start, end in zip(starts, starts[1:] + [horizon_end]):
            held = state(start)
            if start > UNIX_EPOCH and state(start - 1) == held:
                fail(start, "no change there")
            for epoch in (*range(start, end, CHECK_STEP_SECONDS), end - 1):
                if state(epoch) != held:
                    fail(epoch, "a change missing before it")

    def _snapshot(self, zone_name: str, now_epoch: int, tz: ZoneInfo | None = None
                  ) -> tuple[TimezoneState, list[Transition], int]:
        """Build schedule plus its exclusive end from one zdump invocation.

        Search the full unsigned 32-bit epoch range to locate the first omitted
        transition even if it lies beyond the configured response window.
        The normal response is still limited by transition_years/max_transitions.
        """
        end_epoch = now_epoch + int(self.transition_years * 365.2425 * 86400)
        records = self._zdump_records(zone_name, UNIX_EPOCH, UINT32_MAX + 1)
        boundaries = self._boundary_pairs(records)
        if tz is None:
            _, tz = self._read_zone(zone_name)

        current_transition_utc = UNIX_EPOCH
        for _before, after in boundaries:
            if after["transition_utc"] <= now_epoch:
                current_transition_utc = after["transition_utc"]
            else:
                break

        current_offset, current_dst_offset, current_dst = self._state_components(
            zone_name, now_epoch, boundaries, tz
        )
        current = TimezoneState(current_transition_utc, current_offset, current_dst_offset, current_dst)
        future: list[Transition] = []
        horizon_end = UINT32_MAX
        for _before, after in boundaries:
            transition_utc = after["transition_utc"]
            if transition_utc <= now_epoch:
                continue
            if len(future) >= self.max_transitions or transition_utc >= end_epoch:
                horizon_end = transition_utc
                break
            offset, dst_offset, dst = self._state_components(zone_name, transition_utc, boundaries, tz)
            future.append(Transition(transition_utc, offset, dst_offset, dst))
        self._check_schedule(zone_name, tz, now_epoch, boundaries,
                             [current_transition_utc, *(item.transition_utc for item in future)], horizon_end)
        return current, future, horizon_end

    def snapshot(self, zone_name: str, now_epoch: int) -> tuple[TimezoneState, list[Transition]]:
        """Existing internal interface retained for timezone semantic tests."""
        current, future, _ = self._snapshot(zone_name, now_epoch)
        return current, future

    def rounding_cell(self, lat: float, lon: float, lat_prec: int, lon_prec: int,
                      zone_name: str) -> tuple[int, bool]:
        """Return rounded cell half-diagonal in metres and corner disagreement."""
        lat_half = 0.5 * 10 ** -lat_prec
        lon_half = 0.5 * 10 ** -lon_prec
        # Local tangent-plane distances; round upwards to retain a nonzero
        # uncertainty radius for high-precision rounded coordinates.
        radius_m = math.ceil(EARTH_RADIUS_M * math.hypot(
            math.radians(lat_half), math.radians(lon_half) * math.cos(math.radians(lat))))
        ambiguous = False
        for corner_lat in (max(-90.0, lat - lat_half), min(90.0, lat + lat_half)):
            for corner_lon in (lon - lon_half, lon + lon_half):
                corner_lon = (corner_lon + 180.0) % 360.0 - 180.0
                corner_zone = self.timezone_finder.timezone_at(lat=corner_lat, lng=corner_lon)
                if corner_zone is None or not self.same_zone(corner_zone, zone_name):
                    ambiguous = True
        return radius_m, ambiguous

    def pinned_zone(self, raw: str) -> str:
        """Match a requested zone name case-insensitively against the installed tzdata.

        Aliases (links) are accepted and returned under the spelling tzdata uses.
        """
        names = self._zone_names()
        zone = names.get(raw.strip().lower())
        if zone is None:
            raise ServiceError(404, "unknown_zone", "zone is not an IANA timezone in the installed tzdata")
        return zone

    def _zone_names(self) -> dict[str, str]:
        """The zones the host's database holds, by lower-case name.

        available_timezones() also lists the tzdata package's, where that is
        installed: a name with no file here is no zone of this service's.
        """
        root = self._tz_root()
        key = (root, root.stat().st_mtime_ns, self._tzdata_version())
        if key != self._zone_names_key:
            self._zone_names_cache = {name.lower(): name for name in available_timezones()
                                      if (root / name).is_file()}
            self._zone_names_key = key
        return self._zone_names_cache

    def zdump_ready(self) -> bool:
        """zdump there, and a whole schedule made with it. Looked at again after a minute."""
        now = monotonic_time.monotonic()
        if self._zdump_checked is None or now - self._zdump_checked >= ZDUMP_CHECK_INTERVAL:
            self._zdump_checked = now
            try:
                self._snapshot(PROBE_ZONE, int(datetime.now(timezone.utc).timestamp()))
                self._zdump_ok = True
            except ServiceError as exc:
                logger.error("No schedule for %s: %s", PROBE_ZONE, exc)
                self._zdump_ok = False
        return self._zdump_ok

    def _schedule(self, zone_name: str, now_epoch: int
                  ) -> tuple[TimezoneState, list[Transition], int, str, str | None]:
        """Current state, changes, horizon, POSIX rule and release, all of one database.

        A tzdata update replaces its files one at a time while this runs. If
        this zone's changed meanwhile, everything is read again, once.
        """
        for last in (False, True):
            before = self._database_signature(zone_name)
            try:
                raw, tz = self._read_zone(zone_name)
                current, future, horizon_end = self._snapshot(zone_name, now_epoch, tz)
                result = (current, future, horizon_end, self._tzif_posix(raw), self._tzdata_version())
            except ServiceError:
                if last or self._database_signature(zone_name) == before:
                    raise
                continue
            if self._database_signature(zone_name) == before:
                return result
        raise ServiceError(500, "timezone_database_error", "The timezone database is being updated")

    def build_response(self, zone_name: str, source: str, now_epoch: int, *,
                       lat: float | None, lon: float | None, radius_m: int | None,
                       ambiguous: bool = False, geoip_zone: str | None = None) -> dict[str, Any]:
        current, next_transitions, horizon_end, posix, tzdata = self._schedule(zone_name, now_epoch)
        mismatch = bool(geoip_zone) and not self.same_zone(geoip_zone, zone_name)
        # Open sea, by position only: a zone pinned by name is what was asked for.
        ocean = source != "pinned" and re.fullmatch(r"Etc/GMT(?:[+-]\d+)?", zone_name) is not None
        tz_data = {
            "ambiguous": ambiguous or ocean or (source == "geoip" and mismatch),
            "current": [current.as_dict()],
            "geoip_mismatch": source == "gnss" and mismatch,
            "horizon_end": horizon_end,
            "horizon_start": current.transition_utc,
            "next": [item.as_dict() for item in next_transitions],
            "posix": posix,
            "zone": zone_name,
        }
        if tz_data["geoip_mismatch"]:
            tz_data["geoip_zone"] = geoip_zone
        return {
            "data": {
                "boundary": self.boundary_version,
                "boundary_data": self.boundary_data,
                "geoip": self.geoip_build,
                "tzdata": tzdata,
            },
            "generated": now_epoch,
            "leap": self.leap_seconds.state(now_epoch),
            "location": None if lat is None else {"lat": lat, "lon": lon, "radius_m": radius_m},
            "refresh_after": min(now_epoch + DEFAULT_VALIDITY_SECONDS, UINT32_MAX),
            "source": source,
            "tz": tz_data,
            "version": PROTOCOL_VERSION,
        }


def parse_float_arg(name: str) -> float | None:
    value = request.args.get(name)
    if value is None:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ServiceError(400, f"invalid_{name}", f"{name} must be a decimal number") from exc


def parse_precision() -> int | None:
    raw = request.args.get("prec")
    if raw is None:
        return None
    if not re.fullmatch(r"[0-6]", raw):
        raise ServiceError(400, "invalid_prec", "prec must be an integer between 0 and 6")
    return int(raw)


def inferred_precision(raw: str) -> int:
    """Preserve trailing decimal zeros; infer each axis when prec is absent.

    Clamp to the supported maximum so older, higher-precision clients remain
    accepted with a conservative rounding-cell estimate.
    """
    try:
        return min(6, max(0, -Decimal(raw).as_tuple().exponent))
    except (InvalidOperation, OverflowError, TypeError) as exc:
        raise ServiceError(400, "invalid_prec", "Unable to infer coordinate precision") from exc


def validate_coordinates(lat: float, lon: float) -> None:
    if not -90.0 <= lat <= 90.0:
        raise ServiceError(400, "invalid_lat", "lat must be between -90 and 90 degrees")
    if not -180.0 <= lon <= 180.0:
        raise ServiceError(400, "invalid_lon", "lon must be between -180 and 180 degrees")


def get_client_ip(trust_proxy: bool) -> str:
    """Return client IP; forwarded headers are trusted only when configured.

    The last X-Forwarded-For address is the one the trusted proxy added.
    Earlier ones came from the client and could say anything: Apache appends
    to a header the client sent, nginx (as configured here) replaces it, and
    the last address is right for both.
    """
    remote = request.remote_addr or ""
    if not trust_proxy:
        return remote

    forwarded = request.headers.get("X-Forwarded-For", "")
    if not forwarded:
        return remote

    candidate = forwarded.rsplit(",", 1)[-1].strip()
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        logger.warning("Ignoring invalid X-Forwarded-For value")
        return remote
    return candidate


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def create_app() -> Flask:
    """Application factory used by Gunicorn and tests."""
    service = TzInfoService(
        db_path=os.getenv("TZINFO_GEOIP_DB", DEFAULT_DB_PATH),
        transition_years=_env_int(
            "TZINFO_TRANSITION_YEARS", DEFAULT_TRANSITION_YEARS, 1, MAX_TRANSITION_YEARS
        ),
        max_transitions=_env_int(
            "TZINFO_MAX_TRANSITIONS", DEFAULT_MAX_TRANSITIONS, 1, MAX_TRANSITIONS
        ),
        mmdb_check_interval=_env_int(
            "TZINFO_MMDB_CHECK_INTERVAL", DEFAULT_MMDB_CHECK_INTERVAL, 0, 86400
        ),
        leap_seconds_path=os.getenv("TZINFO_LEAP_SECONDS", DEFAULT_LEAP_SECONDS_PATH),
    )
    trust_proxy = _env_bool("TZINFO_TRUST_PROXY", False)
    limiter = RateLimiter(
        _env_int("TZINFO_RATE_PER_HOUR", DEFAULT_RATE_PER_HOUR, 0, 3600),
        _env_int("TZINFO_RATE_BURST", DEFAULT_RATE_BURST, 1, 1000),
    )

    app = Flask(__name__)
    # Keep protocol keys alphabetical.
    app.json.sort_keys = True
    app.extensions["smol_tzinfo"] = service

    @app.errorhandler(ServiceError)
    def handle_service_error(exc: ServiceError):
        return jsonify({"error": {"code": exc.code, "message": exc.message}}), exc.status

    @app.errorhandler(404)
    def handle_404(_exc):
        return jsonify({"error": {"code": "not_found", "message": "Endpoint not found"}}), 404

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc: Exception):
        # Flask hands its own HTTP errors (405, 400, ...) to this handler too:
        # they are the client's, not ours.
        if isinstance(exc, HTTPException):
            code = (exc.name or "error").lower().replace(" ", "_")
            return jsonify({"error": {"code": code, "message": exc.description}}), exc.code
        logger.exception("Unhandled request error: %s", exc)
        return jsonify({"error": {"code": "internal_error", "message": "Internal server error"}}), 500

    @app.get(API_PATH)
    def tzinfo_endpoint():
        # Every request counts, a refused one too.
        client_ip = get_client_ip(trust_proxy)
        wait = limiter.take(client_ip, monotonic_time.monotonic())
        if wait:
            seconds = math.ceil(wait)
            response = jsonify({"error": {"code": "rate_limited",
                                          "message": f"Too many requests: try again in {seconds} s"}})
            response.headers["Retry-After"] = str(seconds)
            return response, 429

        lat = parse_float_arg("lat")
        lon = parse_float_arg("lon")
        prec = parse_precision()
        zone_arg = request.args.get("zone")
        if (lat is None) != (lon is None):
            raise ServiceError(400, "incomplete_coordinates", "lat and lon must be supplied together")
        if zone_arg is not None and (lat is not None or prec is not None):
            raise ServiceError(400, "conflicting_params", "zone cannot be combined with lat, lon or prec")

        geoip = None
        if zone_arg is not None:
            # Pinned by name: no position, so nothing to be ambiguous about.
            source = "pinned"
            zone_name = service.pinned_zone(zone_arg)
            radius_m, ambiguous = None, False
        elif lat is not None and lon is not None:
            validate_coordinates(lat, lon)
            source = "gnss"
            zone_name = service.timezone_from_coordinates(lat, lon)
            lat_prec = prec if prec is not None else inferred_precision(request.args["lat"])
            lon_prec = prec if prec is not None else inferred_precision(request.args["lon"])
            radius_m, ambiguous = service.rounding_cell(lat, lon, lat_prec, lon_prec, zone_name)
            geoip = service.optional_geoip_location(client_ip)
        else:
            source = "geoip"
            geoip = service.location_from_ip(client_ip)
            lat, lon, radius_m = geoip.lat, geoip.lon, geoip.radius_m
            validate_coordinates(lat, lon)
            zone_name = service.timezone_from_coordinates(lat, lon)
            ambiguous = False

        now_epoch = int(datetime.now(timezone.utc).timestamp())
        response = service.build_response(
            zone_name, source, now_epoch, lat=lat, lon=lon, radius_m=radius_m,
            ambiguous=ambiguous, geoip_zone=geoip.zone if geoip else None,
        )
        logger.info("tzinfo source=%s zone=%s", source, zone_name)
        if lat is not None:
            logger.debug("tzinfo coordinates lat=%.6f lon=%.6f", lat, lon)
        return jsonify(response)

    @app.get(HEALTH_PATH)
    def health_endpoint():
        return jsonify({"status": "ok"})

    @app.get(READY_PATH)
    def ready_endpoint():
        checks = {
            "zdump": service.zdump_ready(),
            "timezonefinder": service.timezone_finder is not None,
            "geoip": service.geoip_ready(),
            "leap_seconds": service.leap_seconds.ready(int(datetime.now(timezone.utc).timestamp())),
        }
        # Missing, corrupt or expired leap data is reported but non-gating.
        ready = all(value for name, value in checks.items() if name != "leap_seconds")
        return jsonify({"status": "ready" if ready else "not_ready", **checks}), 200 if ready else 503

    return app


if __name__ == "__main__":
    # Development only. Production uses Gunicorn behind Apache/nginx.
    application = create_app()
    host = os.getenv("TZINFO_BIND", "127.0.0.1")
    port = _env_int("TZINFO_PORT", 8088, 1, 65535)
    application.run(host=host, port=port, debug=False)
