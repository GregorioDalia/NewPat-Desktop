/* One input per process. Let HTSlib build the BAI as in samtools index,
 * observing the compressed bytes on its existing I/O thread. The optional
 * digest must match newpat_scientific.index_reuse.fingerprint exactly. */
#define _DEFAULT_SOURCE
#define _FILE_OFFSET_BITS 64
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <openssl/evp.h>
#include "htslib/sam.h"
#include "hfile_internal.h"

#if HTS_VERSION != 102500
#error "Review the hFILE backend and indexing contract before upgrading HTSlib"
#endif

#define BLOCK (4 * 1024 * 1024)
#define URI "npbai:input.bam"

/* The main thread owns the descriptor. Only the HTSlib reader accesses
 * this state while sam_index_build3 is running. */
static struct {
    int fd, hashing;
    off_t position, hashed;
    EVP_MD_CTX *root, *leaf;
} input;

static int add_length(uint64_t n)
{
    uint64_t bytes = htobe64(n);
    return EVP_DigestUpdate(input.root, &bytes, sizeof bytes);
}

static int finish_leaf(void)
{
    unsigned char digest[32];
    return EVP_DigestFinal_ex(input.leaf, digest, NULL)
        && EVP_DigestUpdate(input.root, digest, sizeof digest);
}

static int append(const unsigned char *data, size_t count)
{
    while (count) {
        size_t used = input.hashed % BLOCK;
        size_t n = count < BLOCK - used ? count : BLOCK - used;
        if (!used && !EVP_DigestInit_ex(input.leaf, EVP_sha256(), NULL)) return 0;
        if (!EVP_DigestUpdate(input.leaf, data, n)) return 0;
        if (used + n == BLOCK && !finish_leaf()) return 0;
        input.hashed += n;
        data += n;
        count -= n;
    }
    return 1;
}

static ssize_t read_bam(hFILE *stream, void *buffer, size_t size)
{
    (void)stream;
    ssize_t n;
    do { n = read(input.fd, buffer, size); } while (n < 0 && errno == EINTR);
    if (n <= 0) return n;

    /* BGZF checks the EOF marker and seeks back. Extend only the contiguous
     * prefix, ignoring the speculative tail and any duplicate read-ahead. */
    off_t start = input.position;
    input.position += n;
    if (input.hashing && start <= input.hashed && input.hashed < input.position) {
        size_t skip = input.hashed - start;
        input.hashing = append((unsigned char *)buffer + skip, n - skip);
    }
    return n;
}

static off_t seek_bam(hFILE *stream, off_t offset, int whence)
{
    (void)stream;
    off_t pos = lseek(input.fd, offset, whence);
    if (pos >= 0) input.position = pos;
    return pos;
}

static int close_bam(hFILE *stream)
{
    (void)stream;
    return 0;  /* Borrowed descriptor. */
}

static hFILE *open_bam(const char *name, const char *mode)
{
    static const struct hFILE_backend backend = {
        .read = read_bam, .seek = seek_bam, .close = close_bam
    };
    if (strcmp(name, URI) || mode[0] != 'r' || strchr(mode, '+')) {
        errno = EINVAL;
        return NULL;
    }
    hFILE *stream = hfile_init(sizeof(hFILE), mode, 0);
    if (stream) stream->backend = &backend;
    return stream;
}

static void save_digest(const char *index_path)
{
    unsigned char key[32];
    if (!input.hashing || (input.hashed % BLOCK && !finish_leaf())
        || !add_length(input.hashed) || !EVP_DigestFinal_ex(input.root, key, NULL))
        return;

    char *path = malloc(strlen(index_path) + sizeof ".sha256");
    if (!path) return;
    sprintf(path, "%s.sha256", index_path);
    /* The parent reads only after successful exit in fresh private scratch. */
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd >= 0) {
        ssize_t n = write(fd, key, sizeof key);
        if (close(fd) < 0 || n != sizeof key) unlink(path);
    }
    free(path);
}

int main(int argc, char **argv)
{
    static const struct hFILE_scheme_handler handler = {
        .open = open_bam, .isremote = hfile_always_local, .provider = "newpat", .priority = 50
    };
    static const char domain[] = "NewPat-BAM-v1"; /* Includes the terminating NUL. */
    int threads = 0, count = 0;
    if ((argc != 6 && argc != 8) || strcmp(argv[1], "index") || strcmp(argv[2], "-b")
        || strcmp(argv[argc - 3], "-o")) return 2;
    if (argc == 8) {
        if (strcmp(argv[3], "-@") || strlen(argv[4]) != 1
            || argv[4][0] < '0' || argv[4][0] > '4') return 2;
        threads = argv[4][0] - '0';
    }
    const char *index_path = argv[argc - 2], *bam = argv[argc - 1];
    /* Initialize the built-in handlers before registering our local reader. */
    if (hfile_list_schemes(NULL, NULL, &count) < 0) return 1;
    hfile_add_scheme_handler("npbai", &handler);
    count = 0;
    if (hfile_list_schemes("newpat", NULL, &count) != 1) return 1;

    struct stat before, after;
    input.fd = open(bam, O_RDONLY | O_NONBLOCK);
    if (input.fd < 0 || fstat(input.fd, &before) < 0 || !S_ISREG(before.st_mode)) {
        fprintf(stderr, "Cannot open regular BAM input: %s\n", bam);
        return 1;
    }
    input.root = EVP_MD_CTX_new();
    input.leaf = EVP_MD_CTX_new();
    input.hashing = input.root && input.leaf && EVP_DigestInit_ex(input.root, EVP_sha256(), NULL)
        && EVP_DigestUpdate(input.root, domain, sizeof domain) && add_length(BLOCK);

    int result = sam_index_build3(URI, index_path, 0, threads);
    if (fstat(input.fd, &after) < 0 || before.st_size != after.st_size
        || before.st_ctim.tv_sec != after.st_ctim.tv_sec || before.st_ctim.tv_nsec != after.st_ctim.tv_nsec
        || before.st_mtim.tv_sec != after.st_mtim.tv_sec || before.st_mtim.tv_nsec != after.st_mtim.tv_nsec)
        result = -1;
    if (close(input.fd) < 0) result = -1;
    if (!result && input.hashed == before.st_size) save_digest(index_path);
    EVP_MD_CTX_free(input.root);
    EVP_MD_CTX_free(input.leaf);
    if (result) fprintf(stderr, "Cannot index BAM input: %s\n", bam);
    return result ? 1 : 0;
}
