/* One managed, coordinate-sorted BGZF BAM. HTSlib owns all decoding,
 * coordinate checks, BAI construction and serialization. Accumulate a
 * conservative whole-file answer while each record is already in memory.
 * No BAM, panel data or read names are written to the report. */
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <htslib/bgzf.h>
#include <htslib/sam.h>

static int needs_panel_check(const bam1_t *read)
{
    /* Superset of the default 'view -f 3 -F 0x704 -e ...' check.
     * Ignore neither off-panel nor low-MAPQ candidates. Any name beginning
     * with '*' is sent to the ordinary check, including the missing name. */
    const unsigned flags = read->core.flag;
    const unsigned required = BAM_FPAIRED | BAM_FPROPER_PAIR;
    if ((flags & required) != required ||
        (flags & (BAM_FUNMAP | BAM_FSECONDARY | BAM_FQCFAIL | BAM_FDUP)))
        return 0;
    const unsigned segment = flags & (BAM_FREAD1 | BAM_FREAD2);
    return (flags & BAM_FSUPPLEMENTARY) ||
           (segment != BAM_FREAD1 && segment != BAM_FREAD2) ||
           read->core.mtid < 0 || !read->core.l_qname || bam_get_qname(read)[0] == '*';
}

static int build(const char *source, const char *destination, int threads, int *review)
{
    int status = -1;
    samFile *in = sam_open(source, "rb");
    if (!in) return -1;
    sam_hdr_t *header = NULL;
    hts_idx_t *index = NULL;
    bam1_t *record = NULL;
    const htsFormat *format = hts_get_format(in);
    if (format->format != bam || format->compression != bgzf) goto done;
    /* Coalesce reads across BGZF blocks before starting the decoder. On
     * Windows drives, each small read may cross the WSL filesystem bridge.
     * HTSlib still owns the file position, BGZF validation and virtual offsets. */
    if (hts_set_opt(in, HTS_OPT_BLOCK_SIZE, 1024 * 1024) != 0) goto done;
    if (hts_set_threads(in, threads) != 0) goto done;
    header = sam_hdr_read(in);
    if (!header || sam_hdr_nref(header) <= 0) goto done;
    for (int i = 0; i < sam_hdr_nref(header); ++i) {
        hts_pos_t size = sam_hdr_tid2len(header, i);
        if (size < 1 || size > (1LL << 29)) goto done;
    }

    /* Standard BAI geometry: 16 KiB leaves and five levels. Offsets point
     * immediately after the header, then immediately after each record. */
    BGZF *stream = in->fp.bgzf;
    index = hts_idx_init(sam_hdr_nref(header), HTS_FMT_BAI, bgzf_tell(stream), 14, 5);
    record = bam_init1();
    if (!index || !record) goto done;
    int count;
    while ((count = sam_read1(in, header, record)) >= 0) {
        if (hts_idx_push(index, record->core.tid, record->core.pos, bam_endpos(record),
                         bgzf_tell(stream), !(record->core.flag & BAM_FUNMAP)) < 0) goto done;
        if (!*review && needs_panel_check(record)) *review = 1;
    }
    if (count != -1 || stream->errcode || hts_idx_finish(index, bgzf_tell(stream)) != 0) goto done;
    /* HTSlib permits older inputs without an EOF marker. Preserve ordinary
     * indexing for those files but never use them to certify a complete check. */
    if (stream->no_eof_block) *review = 1;
    status = hts_idx_save_as(index, source, destination, HTS_FMT_BAI);
done:
    bam_destroy1(record);
    hts_idx_destroy(index);
    sam_hdr_destroy(header);
    if (sam_close(in) != 0) return -1;
    return status;
}

static int64_t micros(clockid_t clock)
{
    struct timespec now;
    if (clock_gettime(clock, &now) != 0) return -1;
    return (int64_t)now.tv_sec * 1000000 + now.tv_nsec / 1000;
}

/* Process-level counts include startup and metadata reads. These are not
 * physical disk operations. Missing procfs must never affect validation. */
static int read_counters(int64_t *calls, int64_t *bytes)
{
    FILE *io = fopen("/proc/self/io", "r");
    if (!io) return 0;
    char line[128];
    int have_calls = 0, have_bytes = 0;
    while (fgets(line, sizeof line, io)) {
        if (sscanf(line, "syscr: %" SCNd64, calls) == 1) have_calls = 1;
        if (sscanf(line, "rchar: %" SCNd64, bytes) == 1) have_bytes = 1;
    }
    fclose(io);
    return have_calls && have_bytes && *calls >= 0 && *bytes >= 0;
}

int main(int argc, char **argv)
{
    /* Parent owns a fresh staging directory and publishes only on success. */
    if (argc != 6 || strcmp(argv[1], "index") || argv[2][0] < '2' ||
        argv[2][0] > '4' || argv[2][1]) return 2;
    int review = 0;
    int64_t start = micros(CLOCK_MONOTONIC);
    if (start < 0 || build(argv[5], argv[3], argv[2][0] - '0', &review) != 0) {
        fputs("Unable to index the complete BAM with HTSlib. Check integrity and coordinate order.\n", stderr);
        return 1;
    }
    int64_t elapsed = micros(CLOCK_MONOTONIC) - start;
    int64_t main_cpu = micros(CLOCK_THREAD_CPUTIME_ID);
    int64_t cpu = micros(CLOCK_PROCESS_CPUTIME_ID);
    if (elapsed < 0 || cpu < 0) return 1;
    FILE *report = fopen(argv[4], "wx");
    if (!report) return 1;
    int64_t calls, bytes;
    const char *answer = review ? "review" : "clear";
    int n = fprintf(report, "checked-bai-v1 %s %" PRId64 " %" PRId64 "\n", answer, elapsed, cpu);
    if (n > 0 && read_counters(&calls, &bytes))
        n = fprintf(report, "read-counters-v1 %" PRId64 " %" PRId64 "\n", calls, bytes);
    if (n > 0 && main_cpu >= 0 && main_cpu <= cpu)
        n = fprintf(report, "main-cpu-v1 %" PRId64 "\n", main_cpu);
    return fclose(report) != 0 || n < 0;
}
