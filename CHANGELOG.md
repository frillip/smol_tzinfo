# Changelog

## Unreleased

First release from this repository. The service was part of smol_clock
(`tzinfo_service/`, taken at `a93aef3`), where its earlier history is.

- **New base path:** `/smol/tzinfo/api/v1/` (was `/smol_clock/api/v1/`). The
  protocol is unchanged: version 1, the same requests and answers.
- **Rate limit:** 12 requests an hour per address (IPv6: per /64), bursts of
  4, `429` with `Retry-After` beyond. `TZINFO_RATE_PER_HOUR=0` turns it off.
- **One Gunicorn worker** (was two): the rate limit lives in the process.
- **Names:** units, folders and the package are `smol-tzinfo` and
  `smol_tzinfo`. The `TZINFO_*` settings keep their names.
- **The client library, `SmolTzinfo`** (`src/`, its tests in `tests/`): the
  portable C99 core of a client. The repository is an Arduino library as it
  stands, with `SmolTzinfo.h` the one header to include: the request, a
  streaming reader of the response, local time by the schedule, and leap
  seconds. No allocation, no floating point.
  It refuses an answer that does not hold together: `next` missing, two states
  in force, times not around `generated`, an offset out of range, `leap.next`
  neither `null` nor whole. TAI−UTC is not given for a time before it applied.
- **The contract test** (`service/tests/test_library.py`): responses rendered
  by the service read by the library on every test run, every zone among them,
  and the library's queries answered by the service.
- **A schedule with changes missing is never sent.** `zdump`'s output was
  taken as far as it was understood, so none at all looked like a zone without
  changes. It must now be understood whole, and agree with `zoneinfo`; if not,
  the answer is a 500 and `/ready` a 503.
- **One timezone database:** names, rules and version all come from the first
  folder in `TZPATH` that holds one. A name only PyPI's `tzdata` has is a 404
  (was 500), a host without `tzdata.zi` works, and a database replaced while
  it is read is read again.
- **Zone boundaries stay current:** installed weekly by a timer, as
  `smol-tzinfo`, and used once checked. A limit on timezonefinder's version had held
  them at tzdata 2026c's.
- **`requirements.lock`:** exact versions, with hashes, of everything else.
- **`data`** also names the boundaries' version (`boundary_data`) and the
  GeoLite2 database's build time (`geoip`).
- **The rate limit's cost is bounded:** at most 10,000 addresses are
  remembered, and each request forgets up to two idle ones, where past 10,000
  each new address had looked through them all.
- **Accounts:** the application is owned by root, and the MaxMind licence key
  is readable only by the updater's account, `smol-tzinfo`, no longer by the
  web service.
