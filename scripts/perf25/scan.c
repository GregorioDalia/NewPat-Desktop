/* Standalone Linux qualification binary, linked only by probe.mk.
 * One mpileup input, no iterator. Intercept the original BAM records before
 * mpileup edits qualities or filters them. Only HTSlib builds the BAI. */
#define _POSIX_C_SOURCE 200809L
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <htslib/bgzf.h>
#include <htslib/hfile.h>
#include <htslib/sam.h>

sam_hdr_t *__real_sam_hdr_read(samFile *);
int __real_sam_read1(samFile *, sam_hdr_t *, bam1_t *);
int __real_hts_close(htsFile *);

static samFile *source, *second;
static hts_idx_t *index_bai;
static int complete, unplaced;
static int32_t previous_tid = -1;
static hts_pos_t previous_pos = -1;

/* Abort the disposable child. The supervising process owns all unpublished
 * files and reaps the other reader even on EPIPE or a failed close. */
static void fail(const char *reason)
{
    fprintf(stderr, "PERF-25: %s\n", reason);
    _Exit(74);
}

sam_hdr_t *__wrap_sam_hdr_read(samFile *file)
{
    const htsFormat *format = hts_get_format(file);
    if (source || !getenv("PERF25_INDEX") || format->format != bam ||
        format->compression != bgzf)
        fail("expected one complete, seekable BGZF BAM");
    source = file;
    if (hts_set_opt(file, HTS_OPT_BLOCK_SIZE, 1024 * 1024) || hts_set_threads(file, 2))
        fail("decoder setup failed");
    sam_hdr_t *header = __real_sam_hdr_read(file);
    kstring_t sort = KS_INITIALIZE;
    /* bam_hdr_read already checked the BGZF EOF marker. Repeating the
     * seek would discard the decoder's initial read-ahead. */
    if (!header || file->fp.bgzf->no_eof_block || sam_hdr_nref(header) <= 0 ||
        sam_hdr_find_tag_hd(header, "SO", &sort) < 0 || strcmp(sort.s, "coordinate"))
        fail("expected coordinate order");
    ks_free(&sort);
    for (int i = 0; i < sam_hdr_nref(header); i++) {
        hts_pos_t size = sam_hdr_tid2len(header, i);
        if (size < 1 || size > (1LL << 29)) fail("not BAI compatible");
    }
    index_bai = hts_idx_init(sam_hdr_nref(header), HTS_FMT_BAI,
                             bgzf_tell(file->fp.bgzf), 14, 5);
    if (!index_bai) fail("index initialization failed");

    /* In the combined trial the second caller has its own BED and options.
     * Its bounded pipe carries unfiltered records in original order. */
    const char *fd = getenv("PERF25_PIPE");
    if (fd) {
        char *end;
        long number = strtol(fd, &end, 10);
        if (*end || number < 3 || number > INT_MAX) fail("invalid pipe");
        hFILE *out = hdopen((int)number, "w");
        if (!out || !(second = hts_hopen(out, "second.bam", "wb0")) ||
            sam_hdr_write(second, header) < 0) fail("second header failed");
    }
    return header;
}

int __wrap_sam_read1(samFile *file, sam_hdr_t *header, bam1_t *record)
{
    if (file != source || !index_bai) fail("unexpected reader");
    if (complete) return -1;
    int n = __real_sam_read1(file, header, record);
    BGZF *stream = file->fp.bgzf;
    if (n >= 0) {
        /* A decreasing dictionary ID can still be indexable by itself. */
        int32_t tid = record->core.tid;
        if (tid < 0) {
            unplaced = 1;
        } else {
            if (unplaced || tid < previous_tid ||
                (tid == previous_tid && record->core.pos < previous_pos)) fail("out of order");
            previous_tid = tid;
            previous_pos = record->core.pos;
        }
        if (hts_idx_push(index_bai, record->core.tid, record->core.pos, bam_endpos(record),
                         bgzf_tell(stream), !(record->core.flag & BAM_FUNMAP)) < 0)
            fail("record order or offset invalid");
        if (second && sam_write1(second, header, record) < 0) fail("second record failed");
    } else {
        if (n != -1 || stream->errcode || stream->no_eof_block ||
            hts_idx_finish(index_bai, bgzf_tell(stream)) != 0) fail("incomplete BAM scan");
        if (second && __real_hts_close(second)) fail("second stream close failed");
        complete = 1;
    }
    return n;
}

int __wrap_hts_close(htsFile *file)
{
    if (file != source) return __real_hts_close(file);
    if (__real_hts_close(file) || !complete || fflush(stdout) || ferror(stdout))
        fail("incomplete input or pileup");
    if (hts_idx_save_as(index_bai, NULL, getenv("PERF25_INDEX"), HTS_FMT_BAI))
        fail("index write failed");
    hts_idx_destroy(index_bai);
    return 0;
}
