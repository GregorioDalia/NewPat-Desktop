# Append to the configured samtools 1.25 Makefile. Never install these binaries.
probe_dir := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
probe_src := $(probe_dir)../../src/newpat_scientific
probe_link = $(AOBJS) $(LZ4OBJS) libst.a $(HTSLIB_LIB) $(CURSES_LIB) -lm $(ALL_LIBS) -lpthread
probe_cc = $(CC) $(CFLAGS) $(ALL_CPPFLAGS) $(ALL_LDFLAGS)
probe_scan = $(probe_dir)scan.c -Wl,--wrap=sam_hdr_read,--wrap=sam_read1,--wrap=hts_close
probe_count = $(probe_dir)reads.c -Wl,--wrap=read
.PHONY: perf25
perf25: samtools
	test -n "$(PERF25_OUT)" && test "$$(./samtools --version-only)" = "1.25+htslib-1.25"
	mkdir -p "$(PERF25_OUT)/plain" "$(PERF25_OUT)/count"
	cp samtools "$(PERF25_OUT)/plain/samtools"
	$(probe_cc) $(probe_scan) -o "$(PERF25_OUT)/plain/scan" $(probe_link)
	$(probe_cc) $(probe_src)/checked_bai.c -o "$(PERF25_OUT)/plain/checked-bai" $(HTSLIB_LIB) -lm $(ALL_LIBS) -lpthread
	$(probe_cc) $(probe_count) -o "$(PERF25_OUT)/count/samtools" $(probe_link)
	$(probe_cc) $(probe_scan) $(probe_count) -o "$(PERF25_OUT)/count/scan" $(probe_link)
	$(probe_cc) $(probe_src)/checked_bai.c $(probe_count) -o "$(PERF25_OUT)/count/checked-bai" $(HTSLIB_LIB) -lm $(ALL_LIBS) -lpthread
	for mode in plain count; do sha256sum "$(PERF25_OUT)/$$mode/samtools" | cut -d' ' -f1 > "$(PERF25_OUT)/$$mode/samtools.sha256"; done
	$(CC) -std=c11 -O2 -fPIC -shared -I"$$(Rscript --vanilla -e 'cat(R.home("include"))')" $(probe_src)/dnp_index.c -o "$(PERF25_OUT)/dnp_index.so"
	$(CC) -std=c11 -O2 -fPIC -shared -DNEWPAT_DNP_WRITER $(probe_src)/dnp_index.c -o "$(PERF25_OUT)/dnp_writer.so"
