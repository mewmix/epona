/* Research-only bridge from the pinned CPython scanner to the Zig classifier. */
extern size_t epona_scan_baseline(const unsigned char *, size_t, int, int);
#ifdef EPONA_SCAN_AVX2
extern size_t epona_scan_avx2(const unsigned char *, size_t, int, int);
#endif

#ifdef EPONA_SCAN_COUNT
static unsigned long long scan_spans, scan_units, scan_avx2;

static PyObject *epona_string_scan_stats(PyObject *module, PyObject *unused)
{
    return Py_BuildValue("(KKK)", scan_spans, scan_units, scan_avx2);
}
#endif

static inline Py_ssize_t epona_string_scan(const unsigned char *text, Py_ssize_t len,
                                         int kind, int strict)
{
    size_t skipped;
    int avx2 = 0;
#ifdef EPONA_SCAN_AVX2
    avx2 = len >= 32 / kind && __builtin_cpu_supports("avx2");
    if (avx2)
        skipped = epona_scan_avx2(text, (size_t)len, kind, strict);
    else
#endif
        skipped = epona_scan_baseline(text, (size_t)len, kind, strict);
#ifdef EPONA_SCAN_COUNT
    scan_spans++;
    scan_units += skipped;
    scan_avx2 += avx2;
#endif
    return (Py_ssize_t)skipped;
}
