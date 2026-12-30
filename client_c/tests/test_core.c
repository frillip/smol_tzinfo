/*
 * client_c on the host: the JSON reader with this client's limits, the
 * response (against two real /tzinfo responses, one's location moved), the
 * schedule, the leap seconds and the request. The contract test
 * (service/tests/test_client_c.py) feeds it responses rendered by the
 * service itself.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../tzinfo_json.h"
#include "../tzinfo_leap.h"
#include "../tzinfo_request.h"
#include "../tzinfo_response.h"
#include "../tzinfo_schedule.h"

static int checks;
static int failures;

#define CHECK(condition)                                        \
    do                                                          \
    {                                                           \
        checks++;                                               \
        if (!(condition))                                       \
        {                                                       \
            failures++;                                         \
            printf("FAIL line %d: %s\n", __LINE__, #condition); \
        }                                                       \
    } while (0)

static char pretty[4096];
static char compact[4096];

static void read_fixture(const char *name, char *out, size_t size)
{
    FILE *file = fopen(name, "rb");
    size_t length = file != NULL ? fread(out, 1, size - 1U, file) : 0;

    if (length == 0 || length == size - 1U)
    {
        printf("cannot read %s\n", name);
        exit(2);
    }
    fclose(file);
    out[length] = '\0';
}


// text with the first from in it replaced by to, in a buffer of its own.
static const char *replaced(const char *text, const char *from, const char *to)
{
    static char buffers[4][4096]; // so three can be made from each other
    static unsigned turn;
    char *out = buffers[turn++ % 4U];
    const char *at = strstr(text, from);

    if (at == NULL)
    {
        failures++;
        printf("FIXTURE: \"%s\" is not in it\n", from);
        return text;
    }
    snprintf(out, sizeof(buffers[0]), "%.*s%s%s", (int)(at - text), text, to, at + strlen(from));
    return out;
}


// ---- JSON ---------------------------------------------------------------------

// The reader itself is tested where it comes from (smol_assist's client_c):
// here, that this copy works, and what is past its own limits.
static int json_values;
static int json_cut;

static void count_event(void *context, const TzinfoJsonPath *path, TzinfoJsonEvent event,
                        const char *text, size_t length, bool truncated)
{
    (void)context;
    (void)text;
    json_values += event != TZINFO_JSON_OBJECT_END && event != TZINFO_JSON_ARRAY_END;
    json_cut += truncated || (path->depth != 0U && path->level[path->depth - 1U].cut);
    CHECK(length < TZINFO_JSON_TEXT_BYTES && path->depth <= TZINFO_JSON_DEPTH);
}


static TzinfoJsonResult json_parse(const char *text)
{
    TzinfoJson json;

    json_values = 0;
    json_cut = 0;
    tzinfo_json_start(&json, count_event, NULL);
    (void)tzinfo_json_feed(&json, text, strlen(text));
    return tzinfo_json_finish(&json);
}


static void test_json(void)
{
    char text[TZINFO_JSON_TEXT_BYTES + 32];

    CHECK(json_parse(pretty) == TZINFO_JSON_OK && json_values == 58 && json_cut == 0);
    CHECK(json_parse(compact) == TZINFO_JSON_OK && json_values == 59 && json_cut == 0);
    CHECK(json_parse("[[[[[1]]]]]") == TZINFO_JSON_OK && json_values == 1);
    CHECK(json_parse("[[[[[[1]]]]]]") == TZINFO_JSON_OK && json_values == 0); // skipped
    CHECK(json_parse("{\"fifteen_letters\": 1}") == TZINFO_JSON_OK && json_cut == 0);
    CHECK(json_parse("{\"sixteen_letters_\": 1}") == TZINFO_JSON_OK && json_cut == 1);
    memset(text, 'x', sizeof(text));
    text[0] = '"';
    text[TZINFO_JSON_TEXT_BYTES] = '"';
    text[TZINFO_JSON_TEXT_BYTES + 1] = '\0';
    CHECK(json_parse(text) == TZINFO_JSON_OK && json_cut == 0);
    text[TZINFO_JSON_TEXT_BYTES] = 'x';
    text[TZINFO_JSON_TEXT_BYTES + 1] = '"';
    text[TZINFO_JSON_TEXT_BYTES + 2] = '\0';
    CHECK(json_parse(text) == TZINFO_JSON_OK && json_cut == 1);
    CHECK(json_parse("{\"a\": 1,}") == TZINFO_JSON_SYNTAX);
    CHECK(json_parse("{\"a\": 1") == TZINFO_JSON_UNFINISHED);
}


// ---- The response ---------------------------------------------------------------

// In pieces: first bytes, then step at a time (0: all the rest).
static TzinfoParseResult load_cut(TzinfoResponse *response, const char *text, size_t length,
                                  size_t first, size_t step)
{
    size_t at = 0;

    memset(response, 0xA5, sizeof(*response)); // start() must not rely on what was there
    tzinfo_response_start(response);
    while (at < length)
    {
        size_t take = at == 0 && first != 0 ? first : step != 0 ? step : length;

        take = take < length - at ? take : length - at;
        if (!tzinfo_response_feed(response, text + at, take))
        {
            break;
        }
        at += take;
    }
    return tzinfo_response_finish(response);
}


static TzinfoParseResult load(TzinfoResponse *response, const char *text)
{
    return load_cut(response, text, strlen(text), 0, 0);
}


// Refused: nothing of it left to use by mistake.
static bool emptied(const TzinfoResponse *response)
{
    static const TzinfoSchedule no_schedule;
    static const TzinfoLeap no_leap;
    static const TzinfoDetails no_details;

    return memcmp(&response->schedule, &no_schedule, sizeof(no_schedule)) == 0 &&
           memcmp(&response->leap, &no_leap, sizeof(no_leap)) == 0 &&
           memcmp(&response->details, &no_details, sizeof(no_details)) == 0;
}


static bool same_leap(const TzinfoLeap *a, const TzinfoLeap *b)
{
    return a->present == b->present && a->file_valid == b->file_valid &&
           a->hash_valid == b->hash_valid && a->have_dtai == b->have_dtai &&
           a->have_next == b->have_next && a->dtai == b->dtai && a->next_dtai == b->next_dtai &&
           a->next_utc == b->next_utc && a->since_utc == b->since_utc &&
           a->issued_utc == b->issued_utc && a->expires_utc == b->expires_utc;
}


static void test_responses(void)
{
    static TzinfoResponse r;
    const TzinfoSchedule *s = &r.schedule;

    CHECK(load(&r, pretty) == TZINFO_PARSE_OK);
    CHECK(s->valid && s->source == TZINFO_SOURCE_GEOIP && !s->ambiguous);
    CHECK(strcmp(s->zone, "Europe/London") == 0);
    CHECK(strcmp(s->posix, "GMT0BST,M3.5.0/1,M10.5.0") == 0);
    CHECK(s->generated_utc == 1797280184UL && s->refresh_utc == 1797884984UL);
    CHECK(s->count == 9 && s->horizon_end_utc == 1932598800UL);
    CHECK(s->entries[0].utc_seconds == 1792890000UL && !s->entries[0].dst_active);
    CHECK(s->entries[0].dst_offset_s == 3600 && s->entries[0].base_offset_s == 0);
    CHECK(s->entries[1].utc_seconds == 1806195600UL && s->entries[1].dst_active);
    CHECK(s->entries[8].utc_seconds == 1919293200UL);
    CHECK(r.leap.present && r.leap.file_valid && r.leap.hash_valid && r.leap.have_dtai);
    CHECK(r.leap.dtai == 37 && r.leap.since_utc == 1483228800UL && !r.leap.have_next);
    CHECK(r.leap.issued_utc == 1783323897UL && r.leap.expires_utc == 1814140800UL);
    CHECK(r.details.have_location && r.details.lat_e7 == 511789000 &&
          r.details.lon_e7 == -18262000 && r.details.radius_m == 50000);
    CHECK(!r.details.geoip_mismatch && r.details.geoip_zone[0] == '\0');
    CHECK(strcmp(r.details.tzdata, "2026f") == 0);
    CHECK(strcmp(r.details.boundary, "timezonefinder 8.2.0") == 0);

    // The rule's < and > escaped, and MaxMind elsewhere.
    CHECK(load(&r, compact) == TZINFO_PARSE_OK);
    CHECK(s->source == TZINFO_SOURCE_GNSS && strcmp(s->zone, "Antarctica/Troll") == 0);
    CHECK(strcmp(s->posix, "<+00>0<+02>-2,M3.5.0/1,M10.5.0/3") == 0);
    CHECK(s->entries[1].dst_offset_s == 7200 && tzinfo_entry_offset(&s->entries[1]) == 7200);
    CHECK(r.details.geoip_mismatch && strcmp(r.details.geoip_zone, "Europe/London") == 0);
    CHECK(r.details.lat_e7 == -720117000 && r.details.lon_e7 == 25350000);

    CHECK(load(&r, replaced(pretty, "\"geoip\"", "\"pinned\"")) == TZINFO_PARSE_OK &&
          s->source == TZINFO_SOURCE_PINNED);
    CHECK(strcmp(tzinfo_source_name(s->source), "pinned") == 0);
}


static void test_pieces(void)
{
    static TzinfoResponse whole;
    static TzinfoResponse cut;
    const char *const texts[] = {pretty, compact};
    size_t text;

    for (text = 0; text < 2U; text++)
    {
        size_t length = strlen(texts[text]);
        size_t body = strrchr(texts[text], '}') - texts[text]; // the last byte that matters
        size_t at;

        CHECK(load(&whole, texts[text]) == TZINFO_PARSE_OK);
        for (at = 1; at < length; at++)
        {
            size_t way;

            for (way = 0; way < 2U; way++) // cut in two there, and in pieces of that size
            {
                CHECK(load_cut(&cut, texts[text], length, way == 0U ? at : 0, way == 0U ? 0 : at) ==
                      TZINFO_PARSE_OK);
                CHECK(tzinfo_schedule_same(&whole.schedule, &cut.schedule) &&
                      same_leap(&whole.leap, &cut.leap));
            }
            // Cut short there: refused whole.
            CHECK((load_cut(&cut, texts[text], at, 0, 0) == TZINFO_PARSE_JSON && emptied(&cut)) ||
                  at > body);
        }
    }
}


// The keys the other way round: version first, next before current.
static void test_any_order(void)
{
    static TzinfoResponse r;
    static TzinfoResponse sorted;
    static const char reversed[] =
        "{\"version\":1,\"tz\":{\"zone\":\"Europe/London\",\"posix\":\"GMT0BST\","
        "\"next\":[{\"transition_utc\":200,\"offset\":0,\"dst_offset\":3600,\"dst\":true}],"
        "\"horizon_end\":300,\"geoip_mismatch\":false,"
        "\"current\":[{\"transition_utc\":100,\"offset\":0,\"dst_offset\":3600,\"dst\":false}],"
        "\"ambiguous\":true},\"source\":\"gnss\",\"refresh_after\":190,"
        "\"leap\":{\"since\":1,\"next\":{\"utc\":400,\"dtai\":38},\"hash_valid\":true,"
        "\"file_valid\":true,\"expires\":500,\"dtai\":37},\"generated\":150}";
    static const char alphabetical[] =
        "{\"generated\":150,\"leap\":{\"dtai\":37,\"expires\":500,\"file_valid\":true,"
        "\"hash_valid\":true,\"next\":{\"dtai\":38,\"utc\":400},\"since\":1},"
        "\"refresh_after\":190,\"source\":\"gnss\",\"tz\":{\"ambiguous\":true,"
        "\"current\":[{\"dst\":false,\"dst_offset\":3600,\"offset\":0,\"transition_utc\":100}],"
        "\"geoip_mismatch\":false,\"horizon_end\":300,"
        "\"next\":[{\"dst\":true,\"dst_offset\":3600,\"offset\":0,\"transition_utc\":200}],"
        "\"posix\":\"GMT0BST\",\"zone\":\"Europe/London\"},\"version\":1}";

    CHECK(load(&r, reversed) == TZINFO_PARSE_OK && load(&sorted, alphabetical) == TZINFO_PARSE_OK);
    CHECK(tzinfo_schedule_same(&r.schedule, &sorted.schedule) && same_leap(&r.leap, &sorted.leap));
    CHECK(r.schedule.count == 2 && r.schedule.entries[0].utc_seconds == 100);
    CHECK(r.leap.have_next && r.leap.next_dtai == 38 && !r.details.have_location);
    // Current after the changes is still held to coming before them.
    CHECK(load(&r, replaced(reversed, "\"transition_utc\":100", "\"transition_utc\":200")) ==
          TZINFO_PARSE_ORDER);
}


#define ENTRY(offset, amount, dst, utc)                                         \
    "{\"dst\": " dst ", \"dst_offset\": " #amount ", \"offset\": " #offset ", " \
    "\"transition_utc\": " #utc "}"

static void test_refused(void)
{
    static TzinfoResponse r;
    static const struct
    {
        const char *from;
        const char *to;
        TzinfoParseResult result;
    } cases[] = {
        {"\"version\": 1", "\"version\": 2", TZINFO_PARSE_VERSION},
        {"\"version\": 1", "\"version\": \"1\"", TZINFO_PARSE_VERSION},
        {"\"version\": 1", "\"vers\": 1", TZINFO_PARSE_VERSION},
        {"\"generated\": 1797280184,", "", TZINFO_PARSE_MISSING},
        {"\"generated\": 1797280184", "\"generated\": 1797280184.5", TZINFO_PARSE_MISSING},
        {"\"generated\": 1797280184", "\"generated\": 4294967296", TZINFO_PARSE_MISSING},
        {"\"generated\": 1797280184", "\"generated\": 99999999999999999999", TZINFO_PARSE_MISSING},
        {"\"generated\": 1797280184", "\"generated\": -1", TZINFO_PARSE_MISSING},
        {"\"refresh_after\": 1797884984,", "", TZINFO_PARSE_MISSING},
        {"\"source\": \"geoip\"", "\"source\": \"elsewhere\"", TZINFO_PARSE_MISSING},
        {"\"tz\": {", "\"zt\": {", TZINFO_PARSE_MISSING},
        {"\"horizon_end\": 1932598800,", "", TZINFO_PARSE_MISSING},
        {"\"ambiguous\": false,", "", TZINFO_PARSE_MISSING},
        {"\"ambiguous\": false", "\"ambiguous\": 0", TZINFO_PARSE_MISSING},
        {"\"geoip_mismatch\": false,", "", TZINFO_PARSE_MISSING},
        {"\"posix\": \"GMT0BST,M3.5.0/1,M10.5.0\",", "", TZINFO_PARSE_MISSING},
        {"\"zone\": \"Europe/London\"", "\"zone\": \"\"", TZINFO_PARSE_MISSING},
        {"\"zone\": \"Europe/London\"", "\"zone\": null", TZINFO_PARSE_MISSING},
        {"\"zone\": \"Europe/London\"",
         "\"zone\": \"Europe/London_with_a_name_far_too_long_to_keep_x\"", TZINFO_PARSE_MISSING},
        {"\"current\": [", "\"currant\": [", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": [5, ", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": null, \"was\": [", TZINFO_PARSE_MISSING},
        // The array itself missing, empty of states, or there twice.
        {"\"next\": [", "\"was\": [", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": [[], ", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": [{}, ", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": {}, \"was\": [", TZINFO_PARSE_MISSING},
        {"\"next\": [", "\"next\": [], \"next\": [", TZINFO_PARSE_MISSING},
        {"\"current\": [", "\"current\": [], \"was\": [", TZINFO_PARSE_MISSING},
        {"\"current\": [", "\"current\": {}, \"was\": [", TZINFO_PARSE_MISSING},
        {"\"current\": [", "\"current\": [" ENTRY(0, 3600, "false", 1792889999) ", ",
         TZINFO_PARSE_MISSING},
        {"\"current\": [", "\"current\": [" ENTRY(0, 3600, "false", 1792889999) "], \"current\": [",
         TZINFO_PARSE_MISSING},
        {"\"transition_utc\": 1806195600", "\"transition\": 1806195600", TZINFO_PARSE_MISSING},
        {"\"dst\": true,", "\"dst\": 1,", TZINFO_PARSE_MISSING},
        {"\"offset\": 0,", "\"offset\": 0.0,", TZINFO_PARSE_MISSING},
        {"\"offset\": 0,", "\"offset\": 86400,", TZINFO_PARSE_RANGE},
        {"\"offset\": 0,", "\"offset\": -86400,", TZINFO_PARSE_RANGE},
        {"\"dst_offset\": 3600,", "\"dst_offset\": 32768,", TZINFO_PARSE_RANGE},
        // Each part in range, and not what they make.
        {"\"current\": [", "\"current\": [" ENTRY(86399, 1, "true", 1792889999) "], \"was\": [",
         TZINFO_PARSE_RANGE},
        {"\"current\": [", "\"current\": [" ENTRY(-86399, -1, "true", 1792889999) "], \"was\": [",
         TZINFO_PARSE_RANGE},
        // Made before the state in force, then at the first change, then stale.
        {"\"generated\": 1797280184", "\"generated\": 1792889999", TZINFO_PARSE_ORDER},
        {"\"generated\": 1797280184", "\"generated\": 1806195600", TZINFO_PARSE_ORDER},
        {"\"refresh_after\": 1797884984", "\"refresh_after\": 1797280184", TZINFO_PARSE_ORDER},
        // The first change at, then before, the state in force.
        {"\"transition_utc\": 1806195600", "\"transition_utc\": 1792890000", TZINFO_PARSE_ORDER},
        {"\"transition_utc\": 1806195600", "\"transition_utc\": 5", TZINFO_PARSE_ORDER},
        // Two at once.
        {"\"transition_utc\": 1824944400", "\"transition_utc\": 1806195600", TZINFO_PARSE_ORDER},
        // The horizon at the last change.
        {"\"horizon_end\": 1932598800", "\"horizon_end\": 1919293200", TZINFO_PARSE_ORDER},
        {"\"file_valid\": true,", "", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"next\": 5", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"next\": []", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"next\": {}", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"was\": null", TZINFO_PARSE_LEAP},
        {"\"leap\": {", "\"leap\": [], \"was\": {", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"next\": {\"utc\": 1814400000}", TZINFO_PARSE_LEAP},
        {"\"next\": null", "\"next\": {\"utc\": 1814400000, \"dtai\": 99999}", TZINFO_PARSE_LEAP},
        {"\"leap\": {", "\"leap\": 37, \"was\": {", TZINFO_PARSE_LEAP},
    };
    size_t index;

    for (index = 0; index < sizeof(cases) / sizeof(cases[0]); index++)
    {
        TzinfoParseResult result = load(&r, replaced(pretty, cases[index].from, cases[index].to));

        if (result != cases[index].result)
        {
            printf("  %s -> %s: %s\n", cases[index].from, cases[index].to,
                   tzinfo_parse_result_name(result));
        }
        CHECK(result == cases[index].result && emptied(&r));
    }
    CHECK(load(&r, "") == TZINFO_PARSE_JSON);
    CHECK(load(&r, "<html><body>502</body></html>") == TZINFO_PARSE_JSON);
    CHECK(load(&r, "[]") == TZINFO_PARSE_VERSION && load(&r, "{}") == TZINFO_PARSE_VERSION);
    CHECK(load(&r, "{\"error\": {\"code\": \"unknown_zone\", \"message\": \"x\"}}") ==
          TZINFO_PARSE_ERROR);
    CHECK(strcmp(r.error_code, "unknown_zone") == 0);
}


static void test_tolerated(void)
{
    static TzinfoResponse r;

    // What a later service may add: at the top, in tz, in an entry, too long, too deep.
    CHECK(load(&r, replaced(pretty, "\"version\": 1",
                            "\"a_key_past_the_limit\": {\"b\": [1]}, "
                            "\"version\": 1")) == TZINFO_PARSE_OK);
    CHECK(load(&r, replaced(pretty, "\"ambiguous\"",
                            "\"safezone\": 12, \"more\": [{\"dst\": 5}], "
                            "\"ambiguous\"")) == TZINFO_PARSE_OK);
    CHECK(load(&r, replaced(pretty, "\"dst\": true,",
                            "\"dst\": true, \"why\": {\"offset\": 9, \"x\": {\"y\": [2]}},")) ==
          TZINFO_PARSE_OK);
    CHECK(r.schedule.count == 9 && r.schedule.entries[1].base_offset_s == 0);

    // A rule or a diagnostic too long: dropped.
    CHECK(load(&r, replaced(pretty, "GMT0BST,M3.5.0/1,M10.5.0",
                            "<+1245>-12:45<+1345>,M9.5.0/2:45,M4.1.0/3:45<+1245>-12:45<+1345>")) ==
              TZINFO_PARSE_OK &&
          r.schedule.posix[0] == '\0');
    CHECK(load(&r, replaced(pretty, "GMT0BST,M3.5.0/1,M10.5.0", "")) == TZINFO_PARSE_OK);
    CHECK(load(&r, replaced(pretty, "timezonefinder 8.2.0",
                            "timezonefinder 8.2.0 and then some")) == TZINFO_PARSE_OK &&
          r.details.boundary[0] == '\0');

    // No leap object, no location, and an invalid file with no values.
    CHECK(load(&r, replaced(pretty, "\"leap\": {", "\"leap\": null, \"was\": {")) ==
              TZINFO_PARSE_OK &&
          !r.leap.present);
    CHECK(load(&r, replaced(pretty, "\"location\": {", "\"location\": null, \"was\": {")) ==
              TZINFO_PARSE_OK &&
          !r.details.have_location);
    CHECK(load(&r, replaced(replaced(pretty, "\"dtai\": 37", "\"dtai\": null"),
                            "\"expires\": 1814140800", "\"expires\": null")) == TZINFO_PARSE_OK);
    CHECK(r.leap.present && !r.leap.have_dtai && !r.leap.file_valid);

    // An invalid leap file's odd change costs its leap seconds, not the zone.
    CHECK(load(&r, replaced(pretty, "\"next\": null",
                            "\"next\": {\"utc\": 1814400001, \"dtai\": 39}")) == TZINFO_PARSE_OK);
    CHECK(r.schedule.valid && r.leap.have_next);

    // Each time held against generated by itself, the others out of its way.
    {
        const char *late =
            replaced(pretty, "\"refresh_after\": 1797884984", "\"refresh_after\": 4000000000");

        CHECK(load(&r, late) == TZINFO_PARSE_OK);
        CHECK(load(&r, replaced(late, "\"generated\": 1797280184", "\"generated\": 1806195600")) ==
              TZINFO_PARSE_ORDER);
        late = replaced(late, "\"next\": [", "\"next\": [], \"was\": [");
        CHECK(load(&r, late) == TZINFO_PARSE_OK);
        CHECK(load(&r, replaced(late, "\"generated\": 1797280184", "\"generated\": 1932598800")) ==
              TZINFO_PARSE_ORDER);
    }

    // At the edges: made in the first second of the state in force, and in
    // the last before a change; the widest offset; no change to come.
    CHECK(load(&r, replaced(pretty, "\"generated\": 1797280184", "\"generated\": 1792890000")) ==
          TZINFO_PARSE_OK);
    CHECK(load(&r,
               replaced(replaced(pretty, "\"generated\": 1797280184", "\"generated\": 1806195599"),
                        "\"refresh_after\": 1797884984", "\"refresh_after\": 1806195600")) ==
          TZINFO_PARSE_OK);
    CHECK(load(&r, replaced(pretty, "\"current\": [",
                            "\"current\": [" ENTRY(86398, 1, "true", 1792889999) "], "
                                                                                 "\"was\": [")) ==
              TZINFO_PARSE_OK &&
          tzinfo_entry_offset(&r.schedule.entries[0]) == TZINFO_OFFSET_MAX);
    // Not active, the amount is not in the offset.
    CHECK(load(&r, replaced(pretty, "\"current\": [",
                            "\"current\": [" ENTRY(86399, 1, "false", 1792889999) "], "
                                                                                  "\"was\": [")) ==
          TZINFO_PARSE_OK);
    CHECK(load(&r, replaced(pretty, "\"next\": [", "\"next\": [], \"was\": [")) ==
              TZINFO_PARSE_OK &&
          r.schedule.count == 1);
}


static void test_horizon(void)
{
    static TzinfoResponse r;
    static char body[8192];
    unsigned sent;

    // Any number of changes: at most TZINFO_SCHEDULE_CHANGES kept, the first
    // left out the horizon.
    for (sent = 0; sent < 40U; sent++)
    {
        size_t used;
        unsigned index;
        unsigned kept = sent < TZINFO_SCHEDULE_CHANGES ? sent : TZINFO_SCHEDULE_CHANGES;

        used = (size_t)snprintf(
            body, sizeof(body),
            "{\"generated\":1,\"refresh_after\":2,\"source\":\"gnss\",\"version\":1,\"tz\":{"
            "\"ambiguous\":false,\"geoip_mismatch\":false,\"horizon_end\":4294967295,"
            "\"posix\":\"\",\"zone\":\"X\",\"current\":[{\"dst\":false,\"dst_offset\":0,"
            "\"offset\":-3600,\"transition_utc\":0}],\"next\":[");
        for (index = 1; index <= sent; index++)
        {
            used += (size_t)snprintf(body + used, sizeof(body) - used,
                                     "%s{\"dst\":false,\"dst_offset\":0,\"offset\":%u,"
                                     "\"transition_utc\":%u}",
                                     index != 1U ? "," : "", index, index * 100U);
        }
        snprintf(body + used, sizeof(body) - used, "]}}");
        CHECK(load(&r, body) == TZINFO_PARSE_OK && r.schedule.count == kept + 1U);
        CHECK(r.schedule.horizon_end_utc == (sent > kept ? (kept + 1U) * 100U : TZINFO_FOREVER));
        CHECK(kept == 0U || r.schedule.entries[kept].base_offset_s == (int32_t)kept);
    }
}


static void test_degrees(void)
{
    static TzinfoResponse r;
    static const struct
    {
        const char *lat;
        bool good;
        int32_t e7;
    } cases[] = {
        {"52", true, 520000000},
        {"0.0", true, 0},
        {"-0.0", true, 0},
        {"51.178860", true, 511788600},
        {"51.17886000000000001", true, 511788600},
        {"-0.00000005", true, -1},
        {"0.00000004", true, 0},
        {"1e-05", true, 100},
        {"-2.5E-6", true, -25},
        {"9e1", true, 900000000},
        {"9e+1", true, 900000000},
        {"1e-99", true, 0},
        {"90", true, 900000000},
        {"-90.0000000", true, -900000000},
        {"90.0000001", false, 0},
        {"91", false, 0},
        {"9e2", false, 0},
        {"9e9", false, 0},
        {"99999999999999999999999", false, 0},
        {"1.2.3", false, 0},
        {"1e", false, 0},
        {"-", false, 0},
    };
    size_t index;

    for (index = 0; index < sizeof(cases) / sizeof(cases[0]); index++)
    {
        char lat[64];

        snprintf(lat, sizeof(lat), "\"lat\": %s", cases[index].lat);
        CHECK(load(&r, replaced(pretty, "\"lat\": 51.1789", lat)) == TZINFO_PARSE_OK);
        if (r.details.have_location != cases[index].good ||
            (cases[index].good && r.details.lat_e7 != cases[index].e7))
        {
            printf("  lat %s: %d, %ld\n", cases[index].lat, r.details.have_location,
                   (long)r.details.lat_e7);
        }
        CHECK(r.details.have_location == cases[index].good);
        CHECK(!cases[index].good || r.details.lat_e7 == cases[index].e7);
    }
}


// Any one byte changed: refused, or still a schedule that holds together.
static void test_damaged(void)
{
    static TzinfoResponse r;
    static const char bytes[] = "\"{}[],:0-9e.x\\ \x01\xff";
    static char text[4096];
    size_t length = strlen(pretty);
    size_t at;
    size_t index;
    unsigned taken = 0;

    for (at = 0; at < length; at++)
    {
        for (index = 0; index < sizeof(bytes); index++) // the NUL too
        {
            uint8_t entry;

            memcpy(text, pretty, length + 1U);
            text[at] = bytes[index];
            if (load_cut(&r, text, length, 0, 7) != TZINFO_PARSE_OK)
            {
                CHECK(emptied(&r));
                continue;
            }
            taken++;
            CHECK(r.schedule.valid && r.schedule.count >= 1U &&
                  r.schedule.count <= TZINFO_SCHEDULE_ENTRIES &&
                  memchr(r.schedule.zone, '\0', TZINFO_ZONE_BYTES) != NULL &&
                  memchr(r.schedule.posix, '\0', TZINFO_POSIX_BYTES) != NULL);
            for (entry = 1; entry < r.schedule.count; entry++)
            {
                CHECK(r.schedule.entries[entry].utc_seconds >
                      r.schedule.entries[entry - 1U].utc_seconds);
            }
            CHECK(r.schedule.horizon_end_utc >
                  r.schedule.entries[r.schedule.count - 1U].utc_seconds);
            CHECK(tzinfo_schedule_covers(&r.schedule, r.schedule.generated_utc) &&
                  tzinfo_schedule_entry_at(&r.schedule, r.schedule.generated_utc) ==
                      &r.schedule.entries[0]);
        }
    }
    CHECK(taken > 100U); // some do pass: a digit in a time, say
}


// ---- The schedule ---------------------------------------------------------------

static void test_schedule(void)
{
    static TzinfoResponse r;
    static const TzinfoSchedule none;
    TzinfoSchedule a;
    TzinfoSchedule b;

    CHECK(load(&r, pretty) == TZINFO_PARSE_OK);
    a = r.schedule;
    CHECK(tzinfo_schedule_entry_at(&a, 0) == &a.entries[0]); // before it all: the first
    CHECK(tzinfo_schedule_entry_at(&a, 1806195599UL) == &a.entries[0]);
    CHECK(tzinfo_schedule_entry_at(&a, 1806195600UL) == &a.entries[1]);
    CHECK(tzinfo_schedule_entry_at(&a, UINT32_MAX) == &a.entries[8]);
    CHECK(tzinfo_entry_offset(&a.entries[0]) == 0 && tzinfo_entry_offset(&a.entries[1]) == 3600);
    CHECK(tzinfo_schedule_next(&a, 0) == &a.entries[1]);
    CHECK(tzinfo_schedule_next(&a, 1806195599UL) == &a.entries[1]);
    CHECK(tzinfo_schedule_next(&a, 1806195600UL) == &a.entries[2]);
    CHECK(tzinfo_schedule_next(&a, 1919293200UL) == NULL);
    CHECK(!tzinfo_schedule_covers(&a, 1792889999UL) && tzinfo_schedule_covers(&a, 1792890000UL));
    CHECK(tzinfo_schedule_covers(&a, 1932598799UL) && !tzinfo_schedule_covers(&a, 1932598800UL));
    CHECK(!tzinfo_schedule_due(&a, 1797884983UL) && tzinfo_schedule_due(&a, 1797884984UL));
    CHECK(tzinfo_schedule_due(&a, 1792889999UL)); // our time is before the schedule
    a.horizon_end_utc = TZINFO_FOREVER;
    CHECK(tzinfo_schedule_covers(&a, UINT32_MAX));

    CHECK(tzinfo_schedule_entry_at(&none, 1) == NULL && tzinfo_schedule_next(&none, 1) == NULL);
    CHECK(!tzinfo_schedule_covers(&none, 1) && tzinfo_schedule_due(&none, 0));

    a = r.schedule;
    b = a;
    b.generated_utc++;
    b.refresh_utc++;
    CHECK(tzinfo_schedule_same(&a, &b)); // the times of the answer do not count
    b = a;
    b.posix[0] = 'X';
    CHECK(!tzinfo_schedule_same(&a, &b));
    b = a;
    b.ambiguous = true;
    CHECK(!tzinfo_schedule_same(&a, &b));
    b = a;
    b.entries[8].dst_offset_s++;
    CHECK(!tzinfo_schedule_same(&a, &b));
    b.count--;
    a.count--;
    CHECK(tzinfo_schedule_same(&a, &b)); // nor entries past count
}


// ---- Leap seconds ---------------------------------------------------------------

#define NOW 1797280184UL // 2026-12-14

static TzinfoLeap good_leap(void)
{
    TzinfoLeap leap;

    memset(&leap, 0, sizeof(leap));
    leap.present = leap.file_valid = leap.hash_valid = leap.have_dtai = true;
    leap.dtai = 37;
    leap.since_utc = 1483228800UL;
    leap.expires_utc = 1814140800UL; // 2027-06-28
    return leap;
}


static void test_leap(void)
{
    TzinfoLeap leap = good_leap();
    TzinfoLeapState state;

    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_USABLE);
    CHECK(state.tai_utc_s == 37 && state.change == 0 && state.event_utc == 0 &&
          state.expires_utc == 1814140800UL);
    CHECK(tzinfo_leap_at(&leap, 1814140799UL, &state) == TZINFO_LEAP_USABLE);
    CHECK(tzinfo_leap_at(&leap, 1814140800UL, &state) == TZINFO_LEAP_EXPIRED &&
          state.tai_utc_s == 0);

    leap.have_next = true;
    leap.next_utc = 1814400000UL; // 2027-07-01
    leap.next_dtai = 38;
    leap.expires_utc = 1830297600UL;
    CHECK(tzinfo_leap_at(&leap, 1814399999UL, &state) == TZINFO_LEAP_USABLE);
    CHECK(state.tai_utc_s == 37 && state.change == 1 && state.event_utc == 1814400000UL);
    CHECK(tzinfo_leap_at(&leap, 1814400000UL, &state) == TZINFO_LEAP_USABLE);
    CHECK(state.tai_utc_s == 38 && state.change == 0 && state.event_utc == 0);
    leap.next_dtai = 36;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_USABLE && state.change == -1);
    leap.next_dtai = 39;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_BAD_CHANGE && state.tai_utc_s == 0);
    leap.next_dtai = 37;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_BAD_CHANGE);
    leap.next_dtai = INT16_MIN;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_BAD_CHANGE);
    leap.next_dtai = 38;
    leap.next_utc = 1814400001UL; // not a midnight
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_BAD_CHANGE && state.tai_utc_s == 0);
    leap.next_utc = leap.since_utc; // no later than the value it would follow
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_BAD_CHANGE);

    // Before the value's own time: an earlier one held, which is not here.
    leap = good_leap();
    CHECK(tzinfo_leap_at(&leap, 1483228800UL, &state) == TZINFO_LEAP_USABLE);
    CHECK(tzinfo_leap_at(&leap, 1483228799UL, &state) == TZINFO_LEAP_NOT_YET &&
          state.tai_utc_s == 0 && state.expires_utc == 0);
    CHECK(tzinfo_leap_at(&leap, 0, &state) == TZINFO_LEAP_NOT_YET);

    leap = good_leap();
    leap.present = false;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_ABSENT);
    leap = good_leap();
    leap.hash_valid = false;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_INVALID);
    leap = good_leap();
    leap.file_valid = false;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_INVALID);
    leap = good_leap();
    leap.have_dtai = false;
    CHECK(tzinfo_leap_at(&leap, NOW, &state) == TZINFO_LEAP_NO_VALUE);
    CHECK(strcmp(tzinfo_leap_use_name(TZINFO_LEAP_EXPIRED), "expired") == 0);
}


// ---- The request ----------------------------------------------------------------

static void test_request(void)
{
    static const struct
    {
        int32_t lat;
        int32_t lon;
        uint8_t decimals;
        const char *query;
    } cases[] = {
        {511788600, -18261760, 0, "?lat=51&lon=-2&prec=0"},
        {511788600, -18261760, 1, "?lat=51.2&lon=-1.8&prec=1"},
        {511788600, -18261760, 2, "?lat=51.18&lon=-1.83&prec=2"},
        {511788600, -18261760, 6, "?lat=51.178860&lon=-1.826176&prec=6"},
        {4, -4, 6, "?lat=0.000000&lon=0.000000&prec=6"}, // no "-0"
        {5, -5, 6, "?lat=0.000001&lon=-0.000001&prec=6"},
        {-900000000, 1799999999, 2, "?lat=-90.00&lon=180.00&prec=2"},
        {-899999999, -1800000000, 6, "?lat=-90.000000&lon=-180.000000&prec=6"},
    };
    TzinfoPlace place;
    char out[TZINFO_QUERY_BYTES];
    char exact[28];
    size_t index;

    for (index = 0; index < sizeof(cases) / sizeof(cases[0]); index++)
    {
        CHECK(tzinfo_place_from(&place, cases[index].lat, cases[index].lon, cases[index].decimals));
        CHECK(tzinfo_query_place(out, sizeof(out), &place) == strlen(cases[index].query));
        CHECK(strcmp(out, cases[index].query) == 0);
    }
    CHECK(!tzinfo_place_from(&place, 900000001, 0, 2) && !tzinfo_place_from(&place, 0, 0, 7));
    CHECK(!tzinfo_place_from(&place, 0, -1800000001, 2) && place.lon_e7 == 0);

    // The buffer: just enough, one short, none.
    CHECK(tzinfo_place_from(&place, 511788600, -18261760, 2));
    CHECK(tzinfo_query_place(exact, sizeof(exact), &place) == 27);
    CHECK(tzinfo_query_place(exact, sizeof(exact) - 1U, &place) == 0 && exact[0] == '\0');
    CHECK(tzinfo_query_place(exact, 0, &place) == 0);

    // Hysteresis: a whole step (0.01) from the rounded place, not half.
    CHECK(!tzinfo_place_left(&place, 511788600, -18261760));
    CHECK(!tzinfo_place_left(&place, 511900000, -18300000));
    CHECK(tzinfo_place_left(&place, 511900001, -18300000));
    CHECK(tzinfo_place_left(&place, 511800000, -18400001));
    // Either side of the 180 degree meridian is next door.
    CHECK(tzinfo_place_from(&place, -168000000, 1799990000, 2) && place.lon_e7 == 1800000000);
    CHECK(!tzinfo_place_left(&place, -168000000, -1799990000));
    CHECK(tzinfo_place_left(&place, -168000000, -1799800000));

    CHECK(tzinfo_query_zone(out, sizeof(out), "Europe/London") == 19 &&
          strcmp(out, "?zone=Europe/London") == 0);
    CHECK(tzinfo_query_zone(out, sizeof(out), "Etc/GMT+12") != 0 &&
          strcmp(out, "?zone=Etc/GMT%2B12") == 0);
    CHECK(tzinfo_query_zone(out, sizeof(out), "") == 0 && out[0] == '\0');
    CHECK(tzinfo_query_zone(out, sizeof(out), "Europe/London&lat=1") == 0);
    CHECK(tzinfo_zone_name_valid("a23456789012345678901234567890123456789012345b7"));
    CHECK(!tzinfo_zone_name_valid("a23456789012345678901234567890123456789012345b78"));
}


int main(void)
{
    read_fixture("fixtures/tzinfo_pretty.json", pretty, sizeof(pretty));
    read_fixture("fixtures/tzinfo_compact.json", compact, sizeof(compact));
    test_json();
    test_responses();
    test_pieces();
    test_any_order();
    test_refused();
    test_tolerated();
    test_horizon();
    test_degrees();
    test_damaged();
    test_schedule();
    test_leap();
    test_request();
    printf("client_c: %d checks, %d failures\n", checks, failures);
    return failures != 0;
}
