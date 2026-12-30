/*
 * The contract test's reader: /tzinfo responses, as a client reads them, and
 * the queries a client makes.
 *
 *   contract_reader read SEED FILE...
 *   contract_reader place LAT_E7 LON_E7 DECIMALS
 *   contract_reader zone NAME
 *
 * read: feeds each FILE to the response reader in pieces of 1 to 97 bytes
 * (from SEED: different cuts each run), finishes it, and prints what it read
 * as one JSON object a line on stdout. "probes" is what local time is by it,
 * for every PROBE_STEP_S from generated, and at each change and the second
 * before it: [utc, offset, covered, next change or null], as a client's
 * display would ask.
 *
 * place, zone: prints the query.
 *
 * Built against client_c by service/tests/test_client_c.py, or against
 * another copy of the same files (SMOL_TZINFO_C_DIR).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tzinfo_request.h"
#include "tzinfo_response.h"

#define PROBE_STEP_S (30UL * 86400UL + 12345UL) // a month and a bit: any time of day
#define PROBES       90                         // past the service's five years

static char *read_file(const char *name, size_t *length)
{
    FILE *file = fopen(name, "rb");
    char *data;
    long size;

    if (file == NULL || fseek(file, 0, SEEK_END) != 0 || (size = ftell(file)) < 0 ||
        fseek(file, 0, SEEK_SET) != 0)
    {
        return NULL;
    }
    data = malloc((size_t)size + 1U);
    if (data == NULL || fread(data, 1, (size_t)size, file) != (size_t)size)
    {
        return NULL;
    }
    fclose(file);
    *length = (size_t)size;
    return data;
}


// A string member, its comma first unless it is the first.
static void print_text(const char *key, const char *text)
{
    printf("%s\"%s\": \"", strcmp(key, "result") != 0 ? ", " : "", key);
    for (; *text != '\0'; text++)
    {
        if (*text == '"' || *text == '\\')
        {
            putchar('\\');
        }
        if ((unsigned char)*text >= 0x20U)
        {
            putchar(*text);
        }
    }
    putchar('"');
}


static void print_number(const char *key, long long value)
{
    printf(", \"%s\": %lld", key, value);
}


static void print_flag(const char *key, bool value)
{
    printf(", \"%s\": %s", key, value ? "true" : "false");
}


static void print_probe(const TzinfoSchedule *schedule, uint32_t utc, bool first)
{
    const TzinfoEntry *next = tzinfo_schedule_next(schedule, utc);

    printf("%s[%lu, %ld, %s, ", first ? "" : ", ", (unsigned long)utc,
           (long)tzinfo_entry_offset(tzinfo_schedule_entry_at(schedule, utc)),
           tzinfo_schedule_covers(schedule, utc) ? "true" : "false");
    if (next != NULL)
    {
        printf("%lu]", (unsigned long)next->utc_seconds);
    }
    else
    {
        printf("null]");
    }
}


static void print_schedule(const TzinfoSchedule *schedule)
{
    uint8_t index;
    unsigned probe;

    print_flag("valid", schedule->valid);
    print_flag("ambiguous", schedule->ambiguous);
    print_text("source", tzinfo_source_name(schedule->source));
    print_text("zone", schedule->zone);
    print_text("posix", schedule->posix);
    print_number("generated", schedule->generated_utc);
    print_number("refresh", schedule->refresh_utc);
    print_number("horizon_end", schedule->horizon_end_utc);
    printf(", \"entries\": [");
    for (index = 0; index < schedule->count; index++)
    {
        const TzinfoEntry *entry = &schedule->entries[index];

        printf("%s[%lu, %ld, %d, %s]", index != 0U ? ", " : "", (unsigned long)entry->utc_seconds,
               (long)entry->base_offset_s, entry->dst_offset_s,
               entry->dst_active ? "true" : "false");
    }
    printf("], \"probes\": [");
    // Up to the end of 32 bits, where a client's time ends too.
    for (probe = 0; schedule->valid && probe < PROBES &&
                    probe * PROBE_STEP_S <= UINT32_MAX - schedule->generated_utc;
         probe++)
    {
        print_probe(schedule, (uint32_t)(schedule->generated_utc + probe * PROBE_STEP_S),
                    probe == 0U);
    }
    for (index = 1; index < schedule->count; index++)
    {
        print_probe(schedule, schedule->entries[index].utc_seconds - 1U, false);
        print_probe(schedule, schedule->entries[index].utc_seconds, false);
    }
    printf("]");
}


static void print_leap(const TzinfoLeap *leap, uint32_t utc_now)
{
    TzinfoLeapState state;
    TzinfoLeapUse use = tzinfo_leap_at(leap, utc_now, &state);

    printf(", \"leap\": {\"present\": %s", leap->present ? "true" : "false");
    print_flag("file_valid", leap->file_valid);
    print_flag("hash_valid", leap->hash_valid);
    if (leap->have_dtai)
    {
        print_number("dtai", leap->dtai);
        print_number("since", leap->since_utc);
    }
    if (leap->have_next)
    {
        print_number("next_utc", leap->next_utc);
        print_number("next_dtai", leap->next_dtai);
    }
    print_number("issued", leap->issued_utc);
    print_number("expires", leap->expires_utc);
    print_text("use", tzinfo_leap_use_name(use));
    printf(", \"now\": [%d, %d, %lu]}", state.tai_utc_s, state.change,
           (unsigned long)state.event_utc);
}


static void print_details(const TzinfoDetails *details)
{
    print_flag("geoip_mismatch", details->geoip_mismatch);
    print_text("geoip_zone", details->geoip_zone);
    print_text("tzdata", details->tzdata);
    print_text("boundary", details->boundary);
    if (details->have_location)
    {
        printf(", \"location\": [%ld, %ld, %lu]", (long)details->lat_e7, (long)details->lon_e7,
               (unsigned long)details->radius_m);
    }
    else
    {
        printf(", \"location\": null");
    }
}


static int read_one(const char *name, unsigned long *seed)
{
    TzinfoResponse response;
    TzinfoParseResult result;
    size_t length = 0;
    size_t at = 0;
    char *data = read_file(name, &length);

    if (data == NULL)
    {
        fprintf(stderr, "contract_reader: cannot read %s\n", name);
        return 2;
    }
    tzinfo_response_start(&response);
    while (at < length)
    {
        size_t take;

        *seed = *seed * 1103515245UL + 12345UL;
        take = 1U + (size_t)(*seed >> 16) % 97U;
        if (take > length - at)
        {
            take = length - at;
        }
        if (!tzinfo_response_feed(&response, data + at, take))
        {
            break;
        }
        at += take;
    }
    result = tzinfo_response_finish(&response);
    printf("{");
    print_text("result", tzinfo_parse_result_name(result));
    print_text("error_code", response.error_code);
    print_schedule(&response.schedule);
    print_leap(&response.leap, response.schedule.generated_utc);
    print_details(&response.details);
    printf("}\n");
    free(data);
    return 0;
}


int main(int argc, char **argv)
{
    char query[TZINFO_QUERY_BYTES];

    if (argc >= 4 && strcmp(argv[1], "read") == 0)
    {
        unsigned long seed = strtoul(argv[2], NULL, 10);
        int index;

        for (index = 3; index < argc; index++)
        {
            if (read_one(argv[index], &seed) != 0)
            {
                return 2;
            }
        }
        return 0;
    }
    if (argc == 5 && strcmp(argv[1], "place") == 0)
    {
        TzinfoPlace place;

        if (!tzinfo_place_from(&place, (int32_t)strtol(argv[2], NULL, 10),
                               (int32_t)strtol(argv[3], NULL, 10),
                               (uint8_t)strtoul(argv[4], NULL, 10)) ||
            tzinfo_query_place(query, sizeof(query), &place) == 0)
        {
            return 1;
        }
        printf("%s\n", query);
        return 0;
    }
    if (argc == 3 && strcmp(argv[1], "zone") == 0)
    {
        if (tzinfo_query_zone(query, sizeof(query), argv[2]) == 0)
        {
            return 1;
        }
        printf("%s\n", query);
        return 0;
    }
    fprintf(stderr, "usage: contract_reader read SEED FILE... | place LAT_E7 LON_E7 DECIMALS"
                    " | zone NAME\n");
    return 2;
}
