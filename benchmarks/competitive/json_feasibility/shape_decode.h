/* Research probe for the pinned GIL-enabled CPython scanner.
 * A plan holds the previous object's ordered field descriptors at each depth.
 * The input owns the raw spans and the scanner memo owns their canonical names.
 */
#define EPONA_JSON_DEPTH 8
#define EPONA_JSON_FIELDS 32
#define EPONA_JSON_KEY_UNITS 96

typedef struct {
    const char *raw;
    Py_ssize_t units;
} EponaJsonKeySpan;

typedef struct {
    PyObject *names[EPONA_JSON_FIELDS];  /* Ordered name vector, as in BinaryLayout. */
    EponaJsonKeySpan spans[EPONA_JSON_FIELDS];
    unsigned int count;
} EponaJsonLayout;

#ifdef EPONA_JSON_RAW_CACHE
#  define EPONA_JSON_RAW_BUCKETS 128
typedef struct {
    EponaJsonKeySpan span;
    PyObject *name;
} EponaJsonRawEntry;

typedef struct {
    EponaJsonRawEntry entries[2];
    unsigned char used;
    unsigned char replace;
} EponaJsonRawBucket;
#endif

typedef struct EponaJsonContext {
    EponaJsonLayout layouts[EPONA_JSON_DEPTH];
    unsigned int depth;
    uint64_t memo_version;
    bool valid;
#ifdef EPONA_JSON_RAW_CACHE
    EponaJsonRawBucket raw_keys[EPONA_JSON_RAW_BUCKETS];
#endif
} EponaJsonContext;

#ifdef EPONA_JSON_SHAPE_STATS
static unsigned long long shape_hits, shape_misses, shape_disabled, raw_hits;
#  define SHAPE_COUNT(counter) (++(counter))

static PyObject *
epona_shape_stats(PyObject *self, PyObject *unused)
{
    return Py_BuildValue("(KKKK)", shape_hits, shape_misses, shape_disabled, raw_hits);
}
#else
#  define SHAPE_COUNT(counter) ((void)0)
#endif

#ifdef EPONA_JSON_RAW_CACHE
static inline EponaJsonRawBucket *
epona_raw_bucket(EponaJsonContext *context, const char *raw, int kind, Py_ssize_t remaining)
{
    /* A short key stops at its quote, so following whitespace and the value
     * never affect the bucket. The prefix only selects a candidate. */
    unsigned int prefix = 0;
    for (Py_ssize_t i = 0; i < 4 && i < remaining; i++) {
        unsigned int unit = PyUnicode_READ(kind, raw, i);
        prefix = prefix * 31 + unit;
        if (unit == '"') {
            break;
        }
    }
    prefix ^= prefix >> 11;
    return &context->raw_keys[prefix & (EPONA_JSON_RAW_BUCKETS - 1)];
}

static inline const EponaJsonRawEntry *
epona_raw_lookup(const EponaJsonRawBucket *bucket, const char *raw, int kind, Py_ssize_t remaining)
{
    for (unsigned int i = 0; i < bucket->used; i++) {
        const EponaJsonRawEntry *entry = &bucket->entries[i];
        if (entry->span.units <= remaining &&
            memcmp(raw, entry->span.raw, entry->span.units * kind) == 0) {
            return entry;
        }
    }
    return NULL;
}

static inline void
epona_raw_remember(EponaJsonRawBucket *bucket, const char *raw, Py_ssize_t units, PyObject *name)
{
    unsigned int entry;
    if (units > EPONA_JSON_KEY_UNITS) {
        return;
    }
    if (bucket->used < 2) {
        entry = bucket->used++;
    }
    else {
        entry = bucket->replace;
        bucket->replace ^= 1;
    }
    bucket->entries[entry] = (EponaJsonRawEntry){.span = {.raw = raw, .units = units}, .name = name};
}
#endif

static inline uint64_t
epona_memo_version(PyScannerObject *s)
{
    return ((PyDictObject *)s->memo)->ma_version_tag;
}

static inline bool
epona_shape_valid(PyScannerObject *s, EponaJsonContext *context)
{
    uint64_t version = epona_memo_version(s);
    if (context->valid &&
        (context->memo_version != version || (version & DICT_VERSION_MASK))) {
        context->valid = false;
        SHAPE_COUNT(shape_disabled);
    }
    return context->valid;
}

static Py_NO_INLINE PyObject *
epona_shape_scan(PyScannerObject *s, PyObject *text, Py_ssize_t idx, Py_ssize_t *end)
{
    EponaJsonContext context;
    for (unsigned int depth = 0; depth < EPONA_JSON_DEPTH; depth++) {
        context.layouts[depth].count = 0;
    }
    context.depth = 0;
    context.memo_version = epona_memo_version(s);
    context.valid = true;
#ifdef EPONA_JSON_RAW_CACHE
    for (unsigned int bucket = 0; bucket < EPONA_JSON_RAW_BUCKETS; bucket++) {
        context.raw_keys[bucket].used = 0;
        context.raw_keys[bucket].replace = 0;
    }
#endif
    s->epona_shape = &context;
    PyObject *result = scan_once_unicode(s, text, idx, end);
    s->epona_shape = NULL;
    return result;
}
