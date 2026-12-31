# SmolTzinfo API, version 1

Base path: `/smol/tzinfo/api/v1/`. GET only. Responses are JSON with keys in
alphabetical order. Times are Unix seconds, UTC.

| Endpoint | Purpose |
| --- | --- |
| `/tzinfo` | The timezone at a position, a named zone or the caller's GeoIP location: its schedule of transitions, and the leap-second state |
| `/health` | Liveness |
| `/ready` | Readiness of everything the service depends on |

## /tzinfo

```
GET /smol/tzinfo/api/v1/tzinfo?lat=51.18&lon=-1.83&prec=2
GET /smol/tzinfo/api/v1/tzinfo?zone=Europe/London
GET /smol/tzinfo/api/v1/tzinfo
```

A request is one of three kinds, and `source` in the response says which:

| Parameters | `source` | The zone |
| --- | --- | --- |
| `lat`, `lon`, optional `prec` | `gnss` | Found from the position |
| `zone` | `pinned` | The one named |
| none | `geoip` | Found from the caller's public IP address, located with MaxMind GeoLite2 City |

- **`lat` and `lon`** are decimal degrees, both or neither. Round the position before sending it: two decimals (about 1 km) are enough almost everywhere, and the answer says when they are not (`ambiguous`).
- **`prec`**, 0–6, is the number of decimal places the position was rounded to. It sets the rounding cell used for `radius_m` and the ambiguity test. Without it, each coordinate's precision is taken from the number of decimals it was sent with, trailing zeros included, up to 6.
- **`zone`** is an IANA timezone name, matched without regard to case against the host's tzdata. Old names and other aliases (`Asia/Calcutta`) are accepted where the host has them (`tzdata-legacy` on newer Debian and Ubuntu), and are returned as asked for, not as the zone they link to. It cannot be combined with `lat`, `lon` or `prec`.

### Response

Stonehenge, 2026-12-14, tzdata 2026f:

```json
{
  "data": {"boundary": "timezonefinder 9.3.0", "boundary_data": "4.2026.6", "geoip": 1797011341, "tzdata": "2026f"},
  "generated": 1797271536,
  "leap": {
    "dtai": 37,
    "expires": 1814140800,
    "file_valid": true,
    "hash_valid": true,
    "issued": 1783323897,
    "next": null,
    "since": 1483228800
  },
  "location": {"lat": 51.18, "lon": -1.83, "radius_m": 657},
  "refresh_after": 1797876336,
  "source": "gnss",
  "tz": {
    "ambiguous": false,
    "current": [
      {"dst": false, "dst_offset": 3600, "offset": 0, "transition_utc": 1792890000}
    ],
    "geoip_mismatch": false,
    "horizon_end": 1932598800,
    "horizon_start": 1792890000,
    "next": [
      {"dst": true, "dst_offset": 3600, "offset": 0, "transition_utc": 1806195600},
      {"dst": false, "dst_offset": 3600, "offset": 0, "transition_utc": 1824944400}
    ],
    "posix": "GMT0BST,M3.5.0/1,M10.5.0",
    "zone": "Europe/London"
  },
  "version": 1
}
```

(`next` is shortened here. It holds up to eight entries, the last of them 2030-10-27, so `horizon_end` is 2031-03-30.)

At the top level, what the response is:

| Field | Meaning |
| --- | --- |
| `version` | Protocol version, 1 |
| `source` | `gnss`, `pinned` or `geoip` |
| `generated` | UTC epoch the response was evaluated at |
| `refresh_after` | When to ask again at the latest: `generated` plus 7 days |
| `location` | The position the answer was found for. `null` when pinned |
| `data` | What the answer came from: see below |
| `tz` | The timezone |
| `leap` | The leap-second state, or `null` |

### `data`

For tracing a difference between two answers. A client can ignore it.

| Field | Meaning |
| --- | --- |
| `tzdata` | The host's tzdata release, from its `tzdata.zi`. `null` if the host lacks that file |
| `boundary` | What finds the zone from a position, and its version |
| `boundary_data` | The version of the zone boundaries it uses (the `timezonefinder-data` package). `null` where they are part of `boundary`, timezonefinder before 8.3 |
| `geoip` | When MaxMind built the GeoLite2 database in use, Unix time. `null` without one |

### `location`

| Field | Meaning |
| --- | --- |
| `lat`, `lon` | `gnss`: the position as received. `geoip`: MaxMind's position for the address |
| `radius_m` | How far the true position may be from it, metres. `gnss`: half the diagonal of the rounding cell, rounded up. `geoip`: MaxMind's `accuracy_radius` |

A client that moves should keep its own full-precision position beside the response, to tell when to ask again.

### `tz`

| Field | Meaning |
| --- | --- |
| `zone` | The IANA timezone |
| `current` | One entry: the state in force at `generated` |
| `current[0].transition_utc` | When that state began, the latest transition at or before `generated`. 0 if there has been none since 1970 (`Etc/UTC`, say) |
| `next` | The states to come, each in force from its `transition_utc`, in order. Up to `TZINFO_MAX_TRANSITIONS` (8) within `TZINFO_TRANSITION_YEARS` (5) years |
| `horizon_start` | The same as `current[0].transition_utc` |
| `horizon_end` | The first transition not in `next`, or 4294967295 if there is none. The schedule is complete up to it |
| `posix` | The zone's ongoing rule as a POSIX TZ string, the last line of its TZif file. `""` if the file has none. A stopgap past `horizon_end`, when no new answer can be had, and not always right: it holds from the *file's* last transition, which can be long after `horizon_end`. A zone whose changes to come are listed one by one goes by another rule until then: `Asia/Gaza` and `Asia/Hebron` in tzdata 2026f, where it is wrong on about one day in fourteen |
| `ambiguous` | The zone may be wrong for the true position. See below |
| `geoip_mismatch` | `gnss` only: MaxMind places the caller's address in another zone. A diagnostic, and expected for a client away from its network's registered location |
| `geoip_zone` | MaxMind's zone. Present only when `geoip_mismatch` is true |

Each state carries the base offset and the DST adjustment apart:

```
effective offset = offset + (dst ? dst_offset : 0)
```

| Field | Meaning |
| --- | --- |
| `offset` | Base (standard) UTC offset, seconds |
| `dst_offset` | The DST adjustment, seconds. While DST is off it is the amount DST will next apply, so a client can show it, or 0 if DST never applies again (Eucla, Apia) |
| `dst` | Whether `dst_offset` applies |

The states come from the host's tzdata, through Python `zoneinfo` (the state at an instant) and one `zdump` run per request (the transitions), each checked against the other: if they differ the answer is a 500, never a schedule with a change missing. The service follows whatever that tzdata build says, and does not reinterpret rearguard or vanguard data: Ubuntu's build, for instance, gives Dublin a positive DST in summer.

`ambiguous` is true when any of these holds:

1. `gnss`: a corner of the rounding cell is in another zone, or in none. Two names count as one zone when they are the same TZif file, as an alias and its zone are.
2. `gnss` or `geoip`: the position is in open sea (`Etc/GMT`, `Etc/GMT±n`).
3. `geoip`: MaxMind's own zone for the address differs from the one found from its position.

A `pinned` answer is never ambiguous. False means not known to be ambiguous, not safe: a boundary can cross the rounding cell between its corners.

### `leap`

From the host tzdata's `leap-seconds.list` (`TZINFO_LEAP_SECONDS`, by default `/usr/share/zoneinfo/leap-seconds.list`), the IERS/NIST file, read again whenever it changes.

| Field | Meaning |
| --- | --- |
| `dtai` | TAI−UTC in force at `generated`, seconds (37). Like every offset here it is added to UTC: TAI = UTC + `dtai`. `null` before 1972 |
| `since` | When `dtai` took effect. `null` before 1972 |
| `next` | The next change the file announces, `{"utc": epoch, "dtai": n}`, or `null`. `utc` is a midnight, and `dtai` differs by 1 |
| `issued`, `expires` | The file's own dates (its `#$` and `#@` lines), as Unix time. The file is reissued about every six months |
| `file_valid` | The file is complete and consistent: `#$`, `#@` and `#h` once each, at least one entry, every line well formed, entries in time order, each at 00:00 UTC, each a step of 1 |
| `hash_valid` | The SHA-1 over the file's dates and entries matches its `#h` line |

`leap` is `null` if the file cannot be read. A file that is invalid or expired still gives an object, its flags and `expires` saying so: leap-second data never fails a timezone answer. A client should use it only when both flags are true and `expires` is still ahead, and prefer a GNSS receiver's own leap-second data when it has one.

## /health and /ready

`/health` answers `{"status": "ok"}` while the process is up.

`/ready` checks each dependency: `zdump` (a whole schedule made with it, at most once a minute), `timezonefinder`, `geoip` (the GeoLite2 database loaded) and `leap_seconds` (the table readable, valid and not expired). It answers 200 with `"status": "ready"` when the first three are, and 503 with `"not_ready"` otherwise. `leap_seconds` is reported, but as `/tzinfo` answers without it, stale tzdata does not make the service unready.

## Errors

Every error is JSON with an HTTP status:

```json
{"error": {"code": "incomplete_coordinates", "message": "lat and lon must be supplied together"}}
```

| Status | Codes |
| --- | --- |
| 400 | `invalid_lat`, `invalid_lon`, `incomplete_coordinates`, `invalid_prec`, `conflicting_params` (`zone` with `lat`, `lon` or `prec`), `invalid_client_ip`, and Flask's own (`bad_request`) |
| 404 | `not_found` (no such endpoint), `unknown_zone` (`zone` names no timezone the host has), `geoip_not_found` (no location for the address) |
| 405 | `method_not_allowed` (anything but `GET`) |
| 422 | `timezone_not_found` (no zone at the position), `geoip_unresolvable` (a private or local address) |
| 429 | `rate_limited`: over 12 requests an hour per address (IPv6: per /64), bursts of 4. `Retry-After` is set |
| 500 | `timezone_database_error` (no database, or it was replaced while it was read), `zdump_failed` (no transitions, or ones that `zoneinfo` does not agree with), `internal_error` |
| 503 | `geoip_unavailable` |
| 504 | `zdump_timeout` |

Every `/tzinfo` request counts against the limit, one refused with a 400
included. `/health` and `/ready` do not. An operator can change the figures
(`service/README.md`, Settings).

## The caller's address

Behind a reverse proxy, set `TZINFO_TRUST_PROXY=1` and the address is taken from `X-Forwarded-For`. The service takes the last address in that header, the one the proxy itself added. Anything before it came from the client. Without `TZINFO_TRUST_PROXY` the connection's own address is used.

The address is looked up for every request without `zone`: for the zone itself in `geoip` mode, and for `geoip_mismatch` in `gnss` mode, where an address that cannot be located simply gives `false`.

The same address is the rate limit's key. Clients behind one NAT share it.

## Clients

What the service expects of one:

- Ask at start, when it has moved, and by `refresh_after`: about once a week,
  or once a day at most. Keep the last answer across restarts and use it
  until a new one arrives.
- After any failure, wait at least 5 minutes, and longer each time. After a
  `429`, wait at least `Retry-After`.
- Keep the schedule it has when a lookup fails.

Known clients: the Smol Clock (smol_clock, `esp_src/src/tz/`), which refreshes
daily and retries after 5 minutes, doubling to an hour (after 30 seconds,
doubling to 5 minutes, while it holds no schedule at all).

## Compatibility

Version 1 changes only by adding keys. What existing clients depend on, and
what must not change without a version 2:

- `version` 1, `generated`, `refresh_after` and `source` at the top; the zone
  and its schedule in `tz`, with every field above; errors as
  `{"error": {"code": ..., "message": ...}}`.
- `next` in ascending order, and `horizon_end` after its last entry.
- `location` and `leap` may be `null`. Inside `leap`, `next` may be `null`.
- The C reader's limits (the library in `src/`): keys up to 15 characters, nesting up to
  5 deep, strings up to 63. Past them it carries on, so an added member cannot
  stop it: a longer key matches nothing, a deeper container is skipped. It
  drops a longer `posix`, and refuses a zone name over 47.
- The C reader refuses an answer, whole, unless: `current` holds one state and
  `next` is there, empty or not; `current`'s transition is at or before
  `generated`, and `next`'s first, `horizon_end` and `refresh_after` are after
  it; each effective offset is within 86399 seconds; and `leap`, if not `null`,
  has `file_valid`, `hash_valid` and `next` (`null` or an object with both its
  members). What `leap` says is judged only when it is used, so an odd leap
  file costs nobody their time zone.
- Clients with a library from before that (then called `client_c`) take a
  missing `next` for an empty one, and would miss the changes.
- Smol Clocks from before the library: a body of up to 8192 bytes, and `next` up
  to 64 entries.
- Checked on every change: `service/tests/test_library.py` renders responses
  with this service and reads them with the library built on the same host.

## Privacy

A request carries the client's position, rounded by the client, and its
address. Neither is kept. The service's log records the source and zone of
each request; coordinates are logged at DEBUG only. The Gunicorn access log in
`deploy/systemd/smol-tzinfo.service` leaves out the query string and the
address. Addresses are held in memory only, for the rate limit. The front
end's own access log is the operator's: see `INSTALL.md`, §6.
