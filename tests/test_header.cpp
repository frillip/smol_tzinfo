/*
 * SmolTzinfo.h as a sketch has it: C++, with nothing included before it, and
 * the library's C functions linked from it.
 */
#include <SmolTzinfo.h>

#include <cstdio>

int main()
{
    static TzinfoResponse response;

    tzinfo_response_start(&response);
    if (tzinfo_response_finish(&response) == TZINFO_PARSE_OK)
    {
        printf("SmolTzinfo.h: an empty response was taken for a good one\n");
        return 1;
    }
    printf("SmolTzinfo.h %s: compiles and links as C++\n", SMOL_TZINFO_VERSION);
    return 0;
}
