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
- **`client_c/`:** the portable C99 core of a client: the request, a streaming
  reader of the response, local time by the schedule, and leap seconds. No
  allocation, no floating point.
- **The contract test** (`service/tests/test_client_c.py`): responses rendered
  by the service read by `client_c` on every test run, every zone among them,
  and `client_c`'s queries answered by the service.
- **Accounts:** the application is owned by root, and the MaxMind licence key
  is readable only by the updater's account, `smol-tzinfo`, no longer by the
  web service.
