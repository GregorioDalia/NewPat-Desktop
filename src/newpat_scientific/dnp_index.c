/* Complete, canonical seven-column samtools rows only. R owns the file,
 * the read window and every allocation, including on an interrupt. */
#define R_NO_REMAP
#include <R.h>
#include <Rinternals.h>
#include <R_ext/Rdynload.h>
#include <stdlib.h>
#include <string.h>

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

static SEXP scan_rows(SEXP bytes) {
    if (TYPEOF(bytes) != RAWSXP || XLENGTH(bytes) > 4 * 1024 * 1024)
        Rf_error("Unexpected DNP read window");
    const unsigned char *src = RAW(bytes);
    int end = 0, rows = 0, longest = 0;
    for (int i = 0, n = LENGTH(bytes); i < n; ++i) {
        if (src[i] == '\n') {
            int length = i + 1 - end;
            if (length < 14) return R_NilValue;
            if (length > longest) longest = length;
            ++rows;
            end = i + 1;
        } else if (src[i] != '\t' && (src[i] < '!' || src[i] > '~')) {
            return R_NilValue;
        }
    }
    if (!rows) return R_NilValue;
    /* Copy only complete rows. Never change R's input or retain a pointer
     * across calls. Each name occupies at least one byte plus a delimiter. */
    char *row = R_alloc(end, 1);
    memcpy(row, src, end);
    const char **names = (const char **)R_alloc(longest / 2 + 1, sizeof(*names));
    SEXP result = PROTECT(Rf_allocVector(VECSXP, 5));
    for (int k = 0; k < 3; ++k)
        SET_VECTOR_ELT(result, k, Rf_allocVector(STRSXP, rows));
    SET_VECTOR_ELT(result, 3, Rf_allocVector(INTSXP, rows));
    int duplicates = 0, remaining = end;
    for (int i = 0; i < rows; ++i) {
        if (i % 256 == 0) R_CheckUserInterrupt();
        char *next = memchr(row, '\n', (size_t)remaining);
        if (!next) goto unsupported;
        *next++ = '\0';
        int length = (int)(next - row);
        remaining -= length;
        INTEGER(VECTOR_ELT(result, 3))[i] = length;
        for (int k = 0; k < 6; ++k) {
            char *tab = strchr(row, '\t');
            if (!tab || tab == row) goto unsupported;
            *tab = '\0';
            /* Avoid retaining arbitrary text as numeric positions. The R
             * reader remains authoritative for every other representation. */
            if (k == 1 && (tab - row > 10 || row[strspn(row, "0123456789")]))
                goto unsupported;
            if (k == 2 && tab - row != 1) goto unsupported;
            if (k < 3) SET_STRING_ELT(VECTOR_ELT(result, k), i, Rf_mkChar(row));
            row = tab + 1;
        }
        if (strchr(row, '\t')) goto unsupported;
        int duplicate = repeated(row, names);
        if (duplicate < 0) goto unsupported;
        duplicates += duplicate;
        row = next;
    }
    SET_VECTOR_ELT(result, 4, Rf_ScalarInteger(duplicates));
    UNPROTECT(1);
    return result;

unsupported:
    UNPROTECT(1);
    return R_NilValue;
}

static const R_CallMethodDef methods[] = {
    {"newpat_scan_rows", (DL_FUNC)&scan_rows, 1},
    {NULL, NULL, 0}
};

void R_init_dnp_index(DllInfo *dll) {
    R_registerRoutines(dll, NULL, methods, NULL, NULL);
    R_useDynamicSymbols(dll, FALSE);
    R_forceSymbols(dll, TRUE);
}
