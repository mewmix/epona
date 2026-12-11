#ifndef EPONA_PLATFORM_COMPAT_H
#define EPONA_PLATFORM_COMPAT_H

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#if defined(_MSC_VER)
#  define EPONA_NOINLINE __declspec(noinline)
#  define EPONA_COLD __declspec(noinline)
#  define EPONA_LIKELY(x) (x)
#  define EPONA_UNLIKELY(x) (x)
#  define EPONA_THREAD_LOCAL __declspec(thread)
#else
#  define EPONA_NOINLINE __attribute__((noinline))
#  define EPONA_COLD __attribute__((noinline, cold))
#  define EPONA_LIKELY(x) __builtin_expect(!!(x), 1)
#  define EPONA_UNLIKELY(x) __builtin_expect(!!(x), 0)
#  define EPONA_THREAD_LOCAL _Thread_local
#endif

#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <windows.h>

static inline uint64_t epona_now_ns(void) {
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) {
        QueryPerformanceFrequency(&freq);
    }
    LARGE_INTEGER counter;
    QueryPerformanceCounter(&counter);
    if (freq.QuadPart <= 0) return 0;
    uint64_t q = (uint64_t)counter.QuadPart;
    uint64_t f = (uint64_t)freq.QuadPart;
    return (q / f) * 1000000000ULL + ((q % f) * 1000000000ULL) / f;
}

static inline void *epona_dlopen(const char *path, char *errbuf, size_t errbuf_sz) {
    int wlen = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (wlen <= 0) {
        snprintf(errbuf, errbuf_sz, "invalid UTF-8 library path (err=%lu)", (unsigned long)GetLastError());
        return NULL;
    }
    wchar_t *wpath = (wchar_t *)malloc((size_t)wlen * sizeof(wchar_t));
    if (!wpath) {
        snprintf(errbuf, errbuf_sz, "out of memory converting library path");
        return NULL;
    }
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wpath, wlen);
    HMODULE mod = LoadLibraryExW(
        wpath,
        NULL,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS
    );
    if (!mod) {
        /* Fallback when path is not absolute (e.g. relative test path) */
        mod = LoadLibraryExW(wpath, NULL, 0);
    }
    DWORD last_err = mod ? 0 : GetLastError();
    free(wpath);
    if (!mod) {
        snprintf(errbuf, errbuf_sz, "LoadLibraryExW failed (err=%lu)", (unsigned long)last_err);
        return NULL;
    }
    return (void *)mod;
}

static inline void *epona_dlsym(void *handle, const char *sym, char *errbuf, size_t errbuf_sz) {
    FARPROC proc = GetProcAddress((HMODULE)handle, sym);
    if (!proc) {
        snprintf(errbuf, errbuf_sz, "GetProcAddress failed (err=%lu)", (unsigned long)GetLastError());
        return NULL;
    }
    return (void *)(uintptr_t)proc;
}

static inline void epona_dlclose(void *handle) {
    if (handle) {
        FreeLibrary((HMODULE)handle);
    }
}

#else

#  include <dlfcn.h>
#  include <time.h>

static inline uint64_t epona_now_ns(void) {
#ifdef __APPLE__
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
#endif
}

static inline void *epona_dlopen(const char *path, char *errbuf, size_t errbuf_sz) {
    void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!handle) {
        const char *err = dlerror();
        snprintf(errbuf, errbuf_sz, "%s", err ? err : "unknown dlopen error");
    }
    return handle;
}

static inline void *epona_dlsym(void *handle, const char *sym, char *errbuf, size_t errbuf_sz) {
    (void)dlerror();
    void *ptr = dlsym(handle, sym);
    if (!ptr) {
        const char *err = dlerror();
        snprintf(errbuf, errbuf_sz, "%s", err ? err : "unknown dlsym error");
    }
    return ptr;
}

static inline void epona_dlclose(void *handle) {
    if (handle) {
        dlclose(handle);
    }
}

#endif

#endif /* EPONA_PLATFORM_COMPAT_H */
