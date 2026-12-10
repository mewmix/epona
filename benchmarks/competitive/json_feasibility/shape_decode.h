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

typedef struct EponaJsonContext {
    EponaJsonLayout layouts[EPONA_JSON_DEPTH];
    unsigned int depth;
    uint64_t memo_version;
    bool valid;
} EponaJsonContext;

#ifdef EPONA_JSON_SHAPE_STATS
static unsigned long long shape_hits, shape_misses, shape_disabled;
#  define SHAPE_COUNT(counter) (++(counter))

static PyObject *
epona_shape_stats(PyObject *self, PyObject *unused)
{
    return Py_BuildValue("(KKK)", shape_hits, shape_misses, shape_disabled);
}
#else
#  define SHAPE_COUNT(counter) ((void)0)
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
    s->epona_shape = &context;
    PyObject *result = scan_once_unicode(s, text, idx, end);
    s->epona_shape = NULL;
    return result;
}
