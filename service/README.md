# smol_tzinfo service

Python, Flask, Gunicorn, behind Apache or nginx (or, on one host, on its own).

```
position ──────────────┐
                       ├─> timezonefinder ─> IANA zone ─┐
address ─> MaxMind ────┘                                ├─> zone
named zone ─> matched against the installed tzdata ─────┘

zone ─┬─> zoneinfo: the state at an instant
      ├─> zdump: the transitions, one run per request
      │     └─> the state in force, the transitions to come, the horizon
      └─> TZif file: the POSIX rule

leap-seconds.list ─> checked (structure, SHA-1) ─> TAI−UTC now and next
```

Around a supplied position, the four corners of its rounding cell are looked
up too, and the answer is flagged ambiguous if any lands in another zone.

- `smol_tzinfo/app.py`: the web service: the lookups, the leap-second table
  and `create_app()`, the Flask application factory. Importing it starts
  nothing. `python -m smol_tzinfo.app` runs it directly, for development.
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

## Tests

In this folder, with the requirements installed (no network, no GeoIP
database):

```bash
python3 -m unittest discover -s tests -t .
```

- `test_timezone_semantics.py`: representative and awkward zones, the
  schedule and its horizon, the POSIX rule, the DST amount while inactive,
  aliases, open sea, the GeoIP comparison, the rounding cell.
- `test_leap_seconds.py`: the `leap` object, from the file tzdata 2026f
  installs and edited copies of it.
- `test_client_c.py`: the contract test. The service's own responses read by
  `../client_c`, built here with the sanitisers, and that client's queries
  answered. Needs gcc, and is skipped without it.
- `test_app.py`: over HTTP. Requests, errors, readiness, the forwarded
  address, the rate limit.

They use the host's `zdump` and tzdata, and expect tzdata 2026f or later. A
later release can change a zone's future and break a dated expectation.

Installation: `INSTALL.md`.
