# SmolTzinfo service

Python, Flask, Gunicorn, behind Apache or nginx (or, on one host, on its own).

```
position ──────────────┐
                       ├─> timezonefinder ─> IANA zone ─┐
address ─> MaxMind ────┘                                ├─> zone
named zone ─> matched against the installed tzdata ─────┘

zone ─┬─> zoneinfo: the state at an instant
      ├─> zdump: the transitions, one run per request
      │     ├─> held against zoneinfo: refused if one is missing or wrong
      │     └─> the state in force, the transitions to come, the horizon
      └─> TZif file: the POSIX rule

leap-seconds.list ─> checked (structure, SHA-1) ─> TAI−UTC now and next
```

All of it comes from one timezone database, the host's: the first folder in
Python's `TZPATH` that holds one. The `tzdata` package from PyPI is never used,
even if something installs it.

`zdump` exits 0 with no output for a file it cannot read, which would look
like a zone without changes, and no client could tell. So every line must be
understood, and `zoneinfo`, which reads the same file by itself, must agree
with each change and with the offset every week between them, up to the
horizon. Otherwise the answer is an error, and a client keeps the schedule it
has.

Around a supplied position, the four corners of its rounding cell are looked
up too, and the answer is flagged ambiguous if any lands in another zone.

- `smol_tzinfo/app.py`: the web service: the lookups, the leap-second table
  and `create_app()`, the Flask application factory. Importing it starts
  nothing. `python -m smol_tzinfo.app` runs it directly, for development.
- `smol_tzinfo/update_boundaries.py`, `check_boundaries.py`: the newest zone
  boundaries, and whether they can be used (Requirements, below).
- `smol_tzinfo/ratelimit.py`: the per-address rate limit.
- `wsgi.py`: the production entry point (`wsgi:app`).
- `tools/tzinfo_qa.py`: checks a running service over HTTP against this
  machine's own zoneinfo.
- `deploy/`: systemd units, Apache and nginx examples, the MaxMind
  credentials file without the credentials.

`geoipupdate` keeps the GeoLite2 City database up to date on a timer. The
service picks up a new one without a restart, and keeps the one it has if the
new one will not open.

## Settings

Environment variables, set in the systemd unit:

| Variable | Default | |
| --- | --- | --- |
| `TZINFO_GEOIP_DB` | `GeoLite2-City.mmdb` | The GeoLite2 City database |
| `TZINFO_TRANSITION_YEARS` | 5 | How far ahead to look for transitions, 1–20 |
| `TZINFO_MAX_TRANSITIONS` | 8 | How many to return, 1–40 |
| `TZINFO_MMDB_CHECK_INTERVAL` | 60 | Seconds between checks for a new database |
| `TZINFO_TRUST_PROXY` | 0 | 1 behind a reverse proxy: the caller's address from `X-Forwarded-For` |
| `TZINFO_RATE_PER_HOUR` | 12 | `/tzinfo` requests an hour per address. 0: no limit |
| `TZINFO_RATE_BURST` | 4 | How many of them at once |
| `TZINFO_LEAP_SECONDS` | `/usr/share/zoneinfo/leap-seconds.list` | The leap-second table |
| `TZINFO_LOG_LEVEL` | `INFO` | `DEBUG` logs positions: not for a public service |
| `TZINFO_BIND`, `TZINFO_PORT` | `127.0.0.1`, 8088 | Running it directly, for development only |

## Requirements

Code is pinned, data is not.

- **`requirements.txt`**: what the code works with.
- **`requirements.lock`**: the exact set a release is tested with and
  production installs: one file for Python 3.10 to 3.14, with hashes, without
  the boundaries.
- **`requirements-boundaries.txt`**: the zone boundaries, always the newest.
  They come as two packages: `timezonefinder-data`, and the `timezonefinder`
  that can read it. A new data format needs a newer `timezonefinder`, so a
  limit on that would stop the data too. `smol_tzinfo/update_boundaries.py`
  installs both in a folder of their own, outside the venv, checks them there,
  and only then points the service at it.

To renew the lock, in this folder:

```bash
pipx run uv pip compile requirements.txt --universal --python-version 3.10 \
    --generate-hashes --upgrade --no-header --no-emit-package timezonefinder \
    --no-emit-package timezonefinder-data -o requirements.lock
```

then put the comment at its top back.

## Tests

In this folder, with the requirements installed (no network, no GeoIP
database):

```bash
python3 -m unittest discover -s tests -t .
```

- `test_timezone_semantics.py`: representative and awkward zones, the
  schedule and its horizon, the POSIX rule, the DST amount while inactive,
  aliases, open sea, the GeoIP comparison, the rounding cell.
- `test_schedule_integrity.py`: `zdump` made to fail in the ways that leave its
  exit status 0, and the database installed in each way a host may have it.
- `test_update_boundaries.py`, `test_check_boundaries.py`: the boundary
  updater, pip played, and what it refuses.
- `test_ratelimit.py`: the limiter by itself, and what a flood of addresses
  can cost.
- `test_leap_seconds.py`: the `leap` object, from the file tzdata 2026f
  installs and edited copies of it.
- `test_library.py`: the contract test. The service's own responses read by
  the library in `../src`, built here with the sanitisers, and that client's queries
  answered. Needs gcc, and is skipped without it.
- `test_app.py`: over HTTP. Requests, errors, readiness, the forwarded
  address, the rate limit.

They use the host's `zdump` and tzdata, and expect tzdata 2026f or later. A
later release can change a zone's future and break a dated expectation.

Installation: `INSTALL.md`.
