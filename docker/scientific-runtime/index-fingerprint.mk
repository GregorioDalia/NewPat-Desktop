# Link the exact static HTSlib used by the bundled samtools build.
include $(HTSDIR)/htslib_static.mk

newpat-index-fingerprint: $(dir $(firstword $(MAKEFILE_LIST)))index-fingerprint.c $(HTSDIR)/libhts.a
	$(CC) $(CPPFLAGS) -O2 -std=c11 -Wall -Wextra -I$(HTSDIR) -o $@ $^ \
	    $(LDFLAGS) $(HTSLIB_static_LDFLAGS) $(HTSLIB_static_LIBS) -lcrypto -pthread
