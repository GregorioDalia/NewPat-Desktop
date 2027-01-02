/* Diagnostic build only. Record the compressed byte ranges returned to
 * HTSlib for one local inode. Never log buffers, path names or identifiers. */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

ssize_t __real_read(int, void *, size_t);

ssize_t __wrap_read(int fd, void *data, size_t count)
{
    ssize_t n = __real_read(fd, data, count);
    int saved = errno;
    const char *input = getenv("PERF25_INPUT"), *directory = getenv("PERF25_LOG");
    if (n > 0 && input && directory) {
        struct stat source, actual;
        if (stat(input, &source) || fstat(fd, &actual)) _Exit(75);
        if (actual.st_dev == source.st_dev && actual.st_ino == source.st_ino) {
            off_t end = lseek(fd, 0, SEEK_CUR);
            char path[4096];
            int len = snprintf(path, sizeof(path), "%s/%ld.reads", directory, (long)getpid());
            if (end < n || len < 0 || len >= (int)sizeof(path)) _Exit(75);
            FILE *log = fopen(path, "a");
            if (!log || fprintf(log, "%jd %jd\n", (intmax_t)(end - n), (intmax_t)end) < 0 ||
                fclose(log)) _Exit(75);
        }
    }
    errno = saved;
    return n;
}
