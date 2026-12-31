# SmolTzinfo

A timezone service you host yourself, for clocks and embedded devices. Send a
position, an IANA zone name, or nothing at all (GeoIP). Get back the zone, the
UTC offset in force, the DST changes to come, a POSIX TZ rule and the
leap-second state, as about 1 KB of JSON. A device needs no timezone database
and no maps, and carries on through the next changes while it is offline.

Written for Smol Clocks; anyone can run the service, and any client can use it.

It does not provide time. A client gets UTC from GNSS, NTP or an RTC, and asks
this only about civil time and TAI−UTC.

```
$ curl 'https://tzinfo.example.org/smol/tzinfo/api/v1/tzinfo?lat=51.18&lon=-1.83&prec=2'
```

## What is here

| Folder | What |
| --- | --- |
| `service/` | The service. API: `service/API.md`; installing: `service/INSTALL.md`; how it works: `service/README.md` |
| `src/` | The client library for low-memory systems, in portable C99: request, streaming response, schedule, leap seconds. With `library.properties`, this repository is an Arduino library as it stands: only `src/` is compiled. See `src/README.md` |
| `tests/` | The library's tests, run on the host. The service's tests also check it against the service's own responses |
| `tools/ci/` | How releases are made, and the runner that makes them |
| `CHANGELOG.md` | What changed in each release |

The library does not fetch by itself yet: that part is planned.

## Service

- **Three ways to ask:** a position, rounded as coarsely as the client likes;
  a zone by name; or neither, and the caller's address is located.
- **A schedule, not an offset:** the state in force and up to eight changes,
  each with its UTC time, base offset and DST amount apart, and the date the
  schedule runs out.
- **Says when it is unsure:** a rounded position near a boundary, or at sea,
  is flagged `ambiguous`.
- **The host's own data:** rules and leap seconds come from the installed
  tzdata, so keeping that package up to date keeps every client right.
- **Open access,** rate-limited per address (12 requests an hour, a burst of
  4). Neither positions nor queries are logged.
- **Deployment:** systemd units and Gunicorn, behind Apache or nginx; on one
  host, Gunicorn on `127.0.0.1` with no front end.
- **Needs:** a free MaxMind account for GeoIP. Without one, positions and
  named zones still work.

## Limitations

- GeoIP is coarse and sometimes wrong (VPNs, carrier-grade NAT), and cannot
  locate a private address.
- The leap-second file expires about twice a year. With an out-of-date tzdata
  the service says so, and clients should not use it.

## Acknowledgements

- Timezone rules: the IANA Time Zone Database.
- Boundaries: timezone-boundary-builder, from OpenStreetMap data
  (© OpenStreetMap contributors, ODbL), through timezonefinder.
- GeoIP: GeoLite2 data created by MaxMind, https://www.maxmind.com. The
  database is not distributed here: each operator downloads it under
  MaxMind's own terms.
- Leap seconds: the IERS and NIST, through tzdata.
