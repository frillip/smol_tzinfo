#!/usr/bin/env python3
"""Whether the installed timezonefinder and its boundaries can be used here.

    python -m smol_tzinfo.check_boundaries

Exit status 0 if so, else 1 with what is wrong. update_boundaries.py runs it
on a new release before the service sees it.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone

from .app import DEFAULT_MAX_TRANSITIONS, DEFAULT_TRANSITION_YEARS, ServiceError, TzInfoService, logger

# Places whose zone no border dispute or new law is likely to move.
PLACES = (
    (51.1789, -1.8262, "Europe/London"),        # Stonehenge
    (40.7128, -74.0060, "America/New_York"),
    (-23.5505, -46.6333, "America/Sao_Paulo"),
    (27.7172, 85.3240, "Asia/Kathmandu"),
    (35.6762, 139.6503, "Asia/Tokyo"),
    (-33.8688, 151.2093, "Australia/Sydney"),
    (-72.0117, 2.5350, "Antarctica/Troll"),
    (30.0, -45.0, "Etc/GMT+3"),                  # open sea
)


def problems(service: TzInfoService) -> list[str]:
    found = []
    # New boundaries can name a zone that the host's tzdata does not have yet:
    # every position in it would be a 500. The older ones still work there.
    known = service._zone_names()
    absent = sorted(name for name in map(str, service.timezone_finder.timezone_names)
                    if name.lower() not in known)
    if absent:
        found.append(f"zones not in the host's tzdata: {', '.join(absent)}")
    now = int(datetime.now(timezone.utc).timestamp())
    for lat, lon, expected in PLACES:
        try:
            zone = service.timezone_from_coordinates(lat, lon)
            service.build_response(zone, "gnss", now, lat=lat, lon=lon, radius_m=1)
        except ServiceError as exc:
            found.append(f"{lat}, {lon}: {exc}")
            continue
        if not service.same_zone(zone, expected):
            found.append(f"{lat}, {lon}: {zone}, not {expected}")
    return found


def main() -> int:
    logger.setLevel(logging.ERROR)
    service = TzInfoService("/nonexistent", DEFAULT_TRANSITION_YEARS, DEFAULT_MAX_TRANSITIONS)
    found = problems(service)
    name = f"{service.boundary_version}, boundaries {service.boundary_data or 'its own'}"
    for line in found:
        print(f"{name}: {line}", file=sys.stderr)
    if not found:
        print(f"{name}: OK")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
