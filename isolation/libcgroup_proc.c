#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

static const char *map_proc_path(const char *path) {
    if (path == NULL) {
        return NULL;
    }
    if (strcmp(path, "/proc/meminfo") == 0) {
        return "/run/cproc/meminfo";
    }
    if (strcmp(path, "/proc/cpuinfo") == 0) {
        return "/run/cproc/cpuinfo";
    }
    if (strcmp(path, "/proc/uptime") == 0) {
        return "/run/cproc/uptime";
    }
    if (strcmp(path, "/proc/loadavg") == 0) {
        return "/run/cproc/loadavg";
    }
    return NULL;
}

static int needs_mode(int flags) {
    if (flags & O_CREAT) {
        return 1;
    }
#ifdef O_TMPFILE
    if ((flags & O_TMPFILE) == O_TMPFILE) {
        return 1;
    }
#endif
    return 0;
}

int open(const char *pathname, int flags, ...) {
    static int (*real_open)(const char *, int, ...) = NULL;
    if (!real_open) {
        real_open = dlsym(RTLD_NEXT, "open");
    }

    mode_t mode = 0;
    int has_mode = needs_mode(flags);
    if (has_mode) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        int fd = has_mode ? real_open(mapped, flags, mode) : real_open(mapped, flags);
        if (fd >= 0) {
            return fd;
        }
    }

    return has_mode ? real_open(pathname, flags, mode) : real_open(pathname, flags);
}

int open64(const char *pathname, int flags, ...) {
    static int (*real_open64)(const char *, int, ...) = NULL;
    if (!real_open64) {
        real_open64 = dlsym(RTLD_NEXT, "open64");
    }

    mode_t mode = 0;
    int has_mode = needs_mode(flags);
    if (has_mode) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        int fd = has_mode ? real_open64(mapped, flags, mode) : real_open64(mapped, flags);
        if (fd >= 0) {
            return fd;
        }
    }

    return has_mode ? real_open64(pathname, flags, mode) : real_open64(pathname, flags);
}

int openat(int dirfd, const char *pathname, int flags, ...) {
    static int (*real_openat)(int, const char *, int, ...) = NULL;
    if (!real_openat) {
        real_openat = dlsym(RTLD_NEXT, "openat");
    }

    mode_t mode = 0;
    int has_mode = needs_mode(flags);
    if (has_mode) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        int fd = has_mode ? real_openat(dirfd, mapped, flags, mode) : real_openat(dirfd, mapped, flags);
        if (fd >= 0) {
            return fd;
        }
    }

    return has_mode ? real_openat(dirfd, pathname, flags, mode) : real_openat(dirfd, pathname, flags);
}

int openat64(int dirfd, const char *pathname, int flags, ...) {
    static int (*real_openat64)(int, const char *, int, ...) = NULL;
    if (!real_openat64) {
        real_openat64 = dlsym(RTLD_NEXT, "openat64");
    }

    mode_t mode = 0;
    int has_mode = needs_mode(flags);
    if (has_mode) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        int fd = has_mode ? real_openat64(dirfd, mapped, flags, mode) : real_openat64(dirfd, mapped, flags);
        if (fd >= 0) {
            return fd;
        }
    }

    return has_mode ? real_openat64(dirfd, pathname, flags, mode) : real_openat64(dirfd, pathname, flags);
}

FILE *fopen(const char *pathname, const char *mode) {
    static FILE *(*real_fopen)(const char *, const char *) = NULL;
    if (!real_fopen) {
        real_fopen = dlsym(RTLD_NEXT, "fopen");
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        FILE *fp = real_fopen(mapped, mode);
        if (fp != NULL) {
            return fp;
        }
    }

    return real_fopen(pathname, mode);
}

FILE *fopen64(const char *pathname, const char *mode) {
    static FILE *(*real_fopen64)(const char *, const char *) = NULL;
    if (!real_fopen64) {
        real_fopen64 = dlsym(RTLD_NEXT, "fopen64");
    }

    const char *mapped = map_proc_path(pathname);
    if (mapped) {
        FILE *fp = real_fopen64(mapped, mode);
        if (fp != NULL) {
            return fp;
        }
    }

    return real_fopen64(pathname, mode);
}
