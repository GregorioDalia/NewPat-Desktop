# Private GNU/Linux experiment. Append to the configured samtools release Makefile.
hash_dir := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
.PHONY: perf26-hash
perf26-hash: samtools
	test -n "$(PERF26_TOOLS)" && test "$$(./samtools --version-only)" = "1.25+htslib-1.25"
	mkdir -p "$(PERF26_TOOLS)"
	$(CC) $(CFLAGS) $(ALL_CPPFLAGS) $(ALL_LDFLAGS) -Wl,--wrap=main,--wrap=read \
	    $(hash_dir)hash.c $(hash_dir)../../src/newpat_scientific/checked_bai.c \
	    -o "$(PERF26_TOOLS)/hash-index" $(HTSLIB_LIB) -lm $(ALL_LIBS) -lpthread -lcrypto

.PHONY: perf26-tools
perf26-tools: perf26-hash
	cp samtools "$(PERF26_TOOLS)/samtools"
	sha256sum samtools | cut -d' ' -f1 > "$(PERF26_TOOLS)/samtools.sha256"
	$(CC) $(CFLAGS) $(ALL_CPPFLAGS) $(ALL_LDFLAGS) $(hash_dir)../../src/newpat_scientific/checked_bai.c \
	    -o "$(PERF26_TOOLS)/checked-bai" $(HTSLIB_LIB) -lm $(ALL_LIBS) -lpthread
