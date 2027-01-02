/* One parser for canonical seven-column samtools rows. The writer builds
 * without libR so acquisition never embeds an R runtime in Python. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef NEWPAT_DNP_WRITER
#define R_NO_REMAP
#include <R.h>
#include <Rinternals.h>
#include <R_ext/Rdynload.h>
#include <stdint.h>
#include <sys/stat.h>
#endif

#define WINDOW (4 * 1024 * 1024)

static int compare_names(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

/* Exact byte equality within one field. Commas have the same meaning as
 * in strsplit(..., fixed=TRUE). Let R handle empty/noncanonical tokens. */
static int repeated(char *field, const char **names) {
    size_t count = 0;
    for (;;) {
        char *end = strchr(field, ',');
        if (field == end || !*field) return -1;
        names[count++] = field;
        if (!end) break;
        *end = '\0';
        field = end + 1;
    }
    qsort(names, count, sizeof(*names), compare_names);
    for (size_t i = 1; i < count; ++i)
        if (!strcmp(names[i - 1], names[i])) return 1;
    return 0;
}

static int measure(const unsigned char *src, int n, int *rows, int *longest) {
    int end = 0;
    *rows = *longest = 0;
    for (int i = 0; i < n; ++i) {
        if (src[i] == '\n') {
            int length = i + 1 - end;
            if (length < 14 || length > WINDOW) return 0;
            if (length > *longest) *longest = length;
            ++*rows;
            end = i + 1;
        } else if (src[i] != '\t' && (src[i] < '!' || src[i] > '~')) {
            return 0;
        }
    }
    return end;
}

/* The caller supplies one complete, mutable row without LF. */
static int parse_row(char *row, const char **names, char **fields) {
    for (int k = 0; k < 6; ++k) {
        char *tab = strchr(row, '\t');
        if (!tab || tab == row) return -1;
        *tab = '\0';
        if (k == 1 && (tab - row > 10 || row[strspn(row, "0123456789")])) return -1;
        if (k == 2 && tab - row != 1) return -1;
        if (k < 3) fields[k] = row;
        row = tab + 1;
    }
    return strchr(row, '\t') ? -1 : repeated(row, names);
}

#ifdef NEWPAT_DNP_WRITER
/* Compact a private copy in place. No read bases, qualities or QNAMEs cross the
 * pipe. Success returns the number of encoded bytes, zero requests a rescan. */
int newpat_compact_rows(char *bytes, int n) {
    int rows, longest;
    if (n <= 0 || n > WINDOW || measure((unsigned char *)bytes, n, &rows, &longest) != n)
        return 0;
    const char **names = malloc((longest / 2 + 1) * sizeof(*names));
    if (!names) return 0;
    char *row = bytes, *out = bytes;
    for (int i = 0; i < rows; ++i) {
        char *next = memchr(row, '\n', (size_t)(bytes + n - row));
        if (!next) goto unsupported;
        *next++ = '\0';
        char *fields[3], suffix[32];
        int duplicate = parse_row(row, names, fields);
        if (duplicate < 0) goto unsupported;
        int prefix = (int)(fields[2] + 1 - row);
        int tail = snprintf(suffix, sizeof(suffix), "\t%d\t%d\n", (int)(next - row), duplicate);
        if (tail < 0 || tail >= (int)sizeof(suffix) || prefix + tail > next - row)
            goto unsupported;
        fields[1][-1] = fields[2][-1] = '\t';
        memmove(out, row, prefix);
        memcpy(out + prefix, suffix, tail);
        out += prefix + tail;
        row = next;
    }
    free(names);
    return (int)(out - bytes);
unsupported:
    free(names);
    return 0;
}
#else
/* Match Python's post-publication stat exactly, including nanoseconds.
 * R doubles cannot reliably encode inode numbers or nanosecond timestamps. */
static SEXP file_stamp(SEXP path) {
    struct stat s;
    if (TYPEOF(path) != STRSXP || XLENGTH(path) != 1 || STRING_ELT(path, 0) == NA_STRING ||
        lstat(Rf_translateChar(STRING_ELT(path, 0)), &s) || !S_ISREG(s.st_mode))
        Rf_error("Cannot verify DNP pileup file");
    char stamp[192];
    snprintf(stamp, sizeof(stamp), "%ju:%ju:%jd:%jd%09ld:%jd%09ld",
             (uintmax_t)s.st_dev, (uintmax_t)s.st_ino, (intmax_t)s.st_size,
             (intmax_t)s.st_mtim.tv_sec, s.st_mtim.tv_nsec,
             (intmax_t)s.st_ctim.tv_sec, s.st_ctim.tv_nsec);
    return Rf_mkString(stamp);
}

static SEXP scan_rows(SEXP bytes) {
    if (TYPEOF(bytes) != RAWSXP || XLENGTH(bytes) > WINDOW)
        Rf_error("Unexpected DNP read window");
    const unsigned char *src = RAW(bytes);
    int rows, longest;
    int end = measure(src, LENGTH(bytes), &rows, &longest);
    if (!end) return R_NilValue;
    /* Copy only complete rows. Never change R's input or retain a pointer
     * across calls. Each name occupies at least one byte plus a delimiter. */
    char *row = R_alloc(end, 1);
    memcpy(row, src, end);
    const char **names = (const char **)R_alloc(longest / 2 + 1, sizeof(*names));
    SEXP result = PROTECT(Rf_allocVector(VECSXP, 5));
    for (int k = 0; k < 3; ++k)
        SET_VECTOR_ELT(result, k, Rf_allocVector(STRSXP, rows));
    SET_VECTOR_ELT(result, 3, Rf_allocVector(INTSXP, rows));
    SET_VECTOR_ELT(result, 4, Rf_allocVector(INTSXP, rows));
    int remaining = end;
    for (int i = 0; i < rows; ++i) {
        if (i % 256 == 0) R_CheckUserInterrupt();
        char *next = memchr(row, '\n', (size_t)remaining);
        if (!next) goto unsupported;
        *next++ = '\0';
        int length = (int)(next - row);
        remaining -= length;
        INTEGER(VECTOR_ELT(result, 3))[i] = length;
        char *fields[3];
        int duplicate = parse_row(row, names, fields);
        if (duplicate < 0) goto unsupported;
        for (int k = 0; k < 3; ++k)
            SET_STRING_ELT(VECTOR_ELT(result, k), i, Rf_mkChar(fields[k]));
        INTEGER(VECTOR_ELT(result, 4))[i] = duplicate;
        row = next;
    }
    UNPROTECT(1);
    return result;

unsupported:
    UNPROTECT(1);
    return R_NilValue;
}

static const R_CallMethodDef methods[] = {
    {"newpat_scan_rows", (DL_FUNC)&scan_rows, 1},
    {"newpat_dnp_file_stamp", (DL_FUNC)&file_stamp, 1},
    {NULL, NULL, 0}
};

void R_init_dnp_index(DllInfo *dll) {
    R_registerRoutines(dll, NULL, methods, NULL, NULL);
    R_useDynamicSymbols(dll, FALSE);
    R_forceSymbols(dll, TRUE);
}
#endif
