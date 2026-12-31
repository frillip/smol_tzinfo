# The SmolTzinfo library

The core of a `/tzinfo` client, in C99 with no dependencies beyond the C
library: what a Smol Clock's ESP32 is built on, and any other embedded client
can be. For Arduino, put the whole repository in the sketchbook's `libraries`
folder (as `SmolTzinfo`), a clone or a git submodule, and include
`SmolTzinfo.h`. Elsewhere, compile the `.c` files here.

It allocates nothing and uses no
floating point. It does not fetch, and never asks the time: the caller brings
the response's bytes, and UTC.

| File | What |
| --- | --- |
| `tzinfo_request.c/.h` | What to ask: a position rounded, whether it has moved since, and the query for a position or a zone name |
| `tzinfo_response.c/.h` | The response read as it arrives, in pieces of any size, never held whole: the schedule, the leap seconds and the diagnostics, or why it was refused. Taken whole or not at all |
| `tzinfo_schedule.c/.h` | Local time: the state in force at an instant, the next change, whether the schedule still covers it, and when to ask again |
| `tzinfo_leap.c/.h` | TAI−UTC at an instant, or why the service's leap seconds must not be used |
| `tzinfo_json.c/.h` | The JSON reader underneath. Generated from SmolAssist's (below) |

Not here, because it depends on where the client runs: the fetch (HTTPS, TLS
buffers), when to retry, and where the schedule is stored. Nor is the POSIX
rule evaluated: it is kept, for a client that wants to go past the horizon.

## Using it

```c
#include <SmolTzinfo.h>

static TzinfoSchedule zone;                     // in use; zeroed: nothing held
static TzinfoResponse response;                 // needed only while reading
char query[TZINFO_QUERY_BYTES];
TzinfoPlace place;

tzinfo_place_from(&place, lat_e7, lon_e7, 2);   // rounded to about 1 km
tzinfo_query_place(query, sizeof(query), &place);
/* GET https://<your service>/smol/tzinfo/api/v1/tzinfo<query> */

tzinfo_response_start(&response);
while (/* body bytes arrive */)
    tzinfo_response_feed(&response, chunk, length);     // false on a JSON error
if (tzinfo_response_finish(&response) == TZINFO_PARSE_OK)
    zone = response.schedule;                   // else keep the one in use

const TzinfoEntry *now = tzinfo_schedule_entry_at(&zone, utc);
if (now != NULL)                                // NULL: nothing held yet
    local = utc + tzinfo_entry_offset(now);
if (tzinfo_schedule_due(&zone, utc))
    /* ask again: service/API.md, Clients, for how often */;
```

Past the horizon `tzinfo_schedule_entry_at()` still gives the last state, and
`tzinfo_schedule_covers()` says it may no longer be right. For TAI−UTC keep
`response.leap` too, and ask `tzinfo_leap_at()` each time: it expires.

A schedule may be stored as it is and read back by the same build:
`TZINFO_SCHEDULE_LAYOUT`, in `tzinfo_schedule.h`.

Sizes, on a 64-bit host: a schedule is 236 bytes, its leap seconds 28, and a
response 704 while it is read. `TZINFO_SCHEDULE_CHANGES` (8) sets how many
changes are kept, 12 bytes each.

## Tests

- `../tests/`: `make` runs the unit tests (`test_core.c`, with two real
  responses in `fixtures/`) with the address and undefined-behaviour
  sanitisers.
- The contract test, `service/tests/test_library.py`, run with the service's
  tests: every zone the host has, positions, GeoIP, leap seconds and errors,
  rendered by the service and read by this code in random pieces, its local
  time checked against the host's own; and this code's queries put to the
  service. It also runs the unit tests. `SMOL_TZINFO_C_DIR=/path/to/src` runs
  it against another copy of these files, such as an earlier release's.

## The JSON reader

`tzinfo_json.[ch]` are generated: SmolAssist's `src/assist_json.[ch]` with the
names changed, so that one firmware can hold both clients, and with this
service's limits. Make a fix there, then:

```bash
python3 tools/sync_json.py --smol-assist ../smol_assist
```

The unit tests fail if a copy was edited here. Whether the original has moved
on since, only `--check` with a checkout can say.

## Version

`SMOL_TZINFO_VERSION` in `SmolTzinfo.h`, and `library.properties`: one version
for the whole repository, so a release may change the service only. The
changelog says which.
