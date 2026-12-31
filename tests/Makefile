# The library (../src) on the host, with the address and undefined-behaviour sanitisers.
# Run: make (the service's tests also run test_core, and the contract test).
CC ?= gcc
CXX ?= g++
SAN := -fsanitize=address,undefined -fno-omit-frame-pointer
CFLAGS ?= -std=c99 -O1 -g -Wall -Wextra -Wpedantic $(SAN)
CXXFLAGS ?= -std=c++17 -O1 -g -Wall -Wextra $(SAN)
SRC := ../src
CORE := tzinfo_json tzinfo_schedule tzinfo_leap tzinfo_response tzinfo_request
HEADERS := $(SRC)/SmolTzinfo.h $(CORE:%=$(SRC)/%.h)

test: version sync test_core test_header
	./test_core
	./test_header

# The version is written twice.
version:
	@v=$$(sed -n 's/^version=//p' ../library.properties | tr -d '\r'); \
	    grep -q "SMOL_TZINFO_VERSION \"$$v\"" $(SRC)/SmolTzinfo.h || \
	    { echo "library.properties says $$v, SmolTzinfo.h does not"; exit 1; }

# The JSON reader, still as it came from smol_assist.
sync:
	python3 ../tools/sync_json.py --check

test_core: test_core.c $(CORE:%=$(SRC)/%.c) $(HEADERS)
	$(CC) $(CFLAGS) -I $(SRC) -o $@ test_core.c $(CORE:%=$(SRC)/%.c)

test_header: test_header.cpp $(CORE:%=%.o)
	$(CXX) $(CXXFLAGS) -I $(SRC) -o $@ test_header.cpp $(CORE:%=%.o)

tzinfo_%.o: $(SRC)/tzinfo_%.c $(HEADERS)
	$(CC) $(CFLAGS) -c -o $@ $<

clean:
	rm -f test_core test_header contract_reader *.o

.PHONY: test version sync clean
