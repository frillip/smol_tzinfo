#ifndef SMOL_TZINFO_H
#define SMOL_TZINFO_H

/*
 * SmolTzinfo's client library: local time from a smol_tzinfo service. This is
 * the one header a sketch includes. What each part does is in its own header,
 * and how they go together in README.md beside this file.
 */

#include "tzinfo_json.h"
#include "tzinfo_leap.h"
#include "tzinfo_request.h"
#include "tzinfo_response.h"
#include "tzinfo_schedule.h"

// The library's version, the same as in library.properties (the tests check).
#define SMOL_TZINFO_VERSION "1.0.0-dev"

#endif
