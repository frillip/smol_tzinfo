# client_c on the host, with the address and undefined-behaviour sanitisers.
# Run: make (the service's tests also run it, and the contract test).
CC ?= gcc
SAN := -fsanitize=address,undefined -fno-omit-frame-pointer
CFLAGS ?= -std=c99 -O1 -g -Wall -Wextra -Wpedantic $(SAN)
SRC := ..
CORE := $(SRC)/tzinfo_json.c $(SRC)/tzinfo_schedule.c $(SRC)/tzinfo_leap.c \
	$(SRC)/tzinfo_response.c $(SRC)/tzinfo_request.c
HEADERS := $(CORE:.c=.h)

test: test_core sync
	./test_core

test_core: test_core.c $(CORE) $(HEADERS)
	$(CC) $(CFLAGS) -o $@ test_core.c $(CORE)

# The JSON reader, still as it came from smol_assist.
sync:
	python3 ../../tools/sync_json.py --check

clean:
	rm -f test_core contract_reader

.PHONY: test sync clean
