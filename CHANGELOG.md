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
- **Accounts:** the application is owned by root, and the MaxMind licence key
  is readable only by the updater's account, `smol-tzinfo`, no longer by the
  web service.
