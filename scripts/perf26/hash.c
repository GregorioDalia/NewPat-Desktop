/* Private Linux experiment linked with the unmodified checked-bai helper.
 * HTSlib 1.25 uses a single reader for the local BAM, including when BGZF
 * decoding is threaded. The helper closes the stream before returning. */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <openssl/evp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

int __real_main(int, char **);
ssize_t __real_read(int, void *, size_t);

static struct stat source;
static EVP_MD_CTX *sha;
static int integrated;
static off_t prefix;
static uint64_t index_bytes, index_reads, eof_probe_bytes, overlap_bytes;

static int unchanged(const struct stat *s)
{
    return s->st_dev == source.st_dev && s->st_ino == source.st_ino &&
           s->st_size == source.st_size &&
           s->st_mtim.tv_sec == source.st_mtim.tv_sec &&
           s->st_mtim.tv_nsec == source.st_mtim.tv_nsec &&
           s->st_ctim.tv_sec == source.st_ctim.tv_sec &&
           s->st_ctim.tv_nsec == source.st_ctim.tv_nsec;
}

/* Both arms observe the same ranges. Never advance the contiguous prefix
 * across an unread gap. HTSlib probes the 28-byte EOF marker early, then
 * seeks back to a position that can overlap the original header buffer. */
static void observe(int fd, const unsigned char *data, ssize_t n)
{
    struct stat s;
    if (fstat(fd, &s)) _Exit(74);
    if (s.st_dev != source.st_dev || s.st_ino != source.st_ino) return;
    off_t end = lseek(fd, 0, SEEK_CUR);
    if (!unchanged(&s) || end < n || end > source.st_size) _Exit(74);
    index_bytes += n;
    index_reads++;
    off_t start = end - n;
    if (start > prefix) {
        if (n != 28 || end != source.st_size) _Exit(74);
        eof_probe_bytes += n;
        return;
    }
    overlap_bytes += (end < prefix ? end : prefix) - start;
    if (end <= prefix) return;
    if (integrated && EVP_DigestUpdate(sha, data + (prefix - start), end - prefix) != 1)
        _Exit(74);
    prefix = end;
}

ssize_t __wrap_read(int fd, void *data, size_t count)
{
    ssize_t n = __real_read(fd, data, count);
    int saved = errno;
    if (n > 0) observe(fd, data, n);
    errno = saved;
    return n;
}

/* Separate descriptor, same digest implementation and 1 MiB read size.
 * Bypass the observer so this pass cannot complete missing index ranges. */
static int separate_pass(const char *path)
{
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    struct stat s;
    static unsigned char data[1024 * 1024];
    off_t bytes = 0;
    int ok = !fstat(fd, &s) && unchanged(&s);
    while (ok) {
        ssize_t n = __real_read(fd, data, sizeof data);
        if (n < 0 && errno == EINTR) continue;
        if (!n) break;
        ok = n > 0 && n <= source.st_size - bytes && EVP_DigestUpdate(sha, data, n) == 1;
        if (ok) bytes += n;
    }
    return close(fd) || !ok || bytes != source.st_size ? -1 : 0;
}

static double seconds(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) _Exit(74);
    return t.tv_sec + t.tv_nsec / 1e9;
}

int __wrap_main(int argc, char **argv)
{
    if (argc != 7 || (strcmp(argv[1], "ordinary") && strcmp(argv[1], "integrated"))) return 2;
    integrated = !strcmp(argv[1], "integrated");
    const char *path = argv[6];
    struct stat after;
    if (stat(path, &source) || !S_ISREG(source.st_mode) || source.st_size <= 0) return 1;
    double start = seconds();
    sha = EVP_MD_CTX_new();
    if (!sha || EVP_DigestInit_ex(sha, EVP_sha256(), NULL) != 1) return 1;
    int rc = __real_main(argc - 1, argv + 1);
    double indexed = seconds();
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length;
    int ok = !rc && prefix == source.st_size && index_bytes == prefix + overlap_bytes + eof_probe_bytes &&
             (integrated || !separate_pass(path)) &&
             EVP_DigestFinal_ex(sha, digest, &length) == 1 && length == 32 &&
             !stat(path, &after) && unchanged(&after);
    EVP_MD_CTX_free(sha);
    if (!ok) return 1;
    double done = seconds();
    for (unsigned int i = 0; i < length; i++) printf("%02x", digest[i]);
    printf(" %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %.9f %.9f\n",
           index_bytes, index_reads, eof_probe_bytes, overlap_bytes, indexed - start, done - start);
    return fflush(stdout) || ferror(stdout);
}
