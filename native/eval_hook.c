#define EPONA_DEFINE_OPCODE_TABLES
#include "py_frame_adapter.h"
#include "partial.h"
#include "set_snapshot.h"
#include "json_bridge.h"


/* =========================================================================
 * Native compiled function ABI (shared with Zig Tier 3 codegen)
 * ========================================================================= */
typedef PyObject *(*ZigNativeFn)(
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
);

typedef struct {
    int64_t lit[7];
    int8_t arg_idx[7];
    uint8_t has_divisor;
} ZaAffinePlan;

typedef PyObject *(*ZaCtxNativeFn)(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
);

typedef struct {
    ZaCtxNativeFn fn;
    const void *ctx;
} ZaCtxKernel;

#include "guarded_lookup.h"
#include "guarded_region.h"
static int g_experimental_semantics = 0;
#include "aggregate_snapshot.h"

#define MAX_PIC_ENTRIES 4
#define MAX_CLOSURE_GUARDS 8
#define MAX_REJECTED_SIGS 8
#define MAX_WATCHED_KEYS_PER_DICT 32

#define ELEM_KIND_ANY   0
#define ELEM_KIND_INT   1
#define ELEM_KIND_FLOAT 2
#define ELEM_KIND_OTHER 3
#define ELEM_KIND_TUP2_I64_LIST_I64  4
#define ELEM_KIND_TUP2_I64_LIST_F64  5
#define ELEM_KIND_TUP2_I64_TUPLE_F64 6

typedef enum {
    ZA_STATUS_OK = 0,
    ZA_STATUS_TYPE_MISMATCH = 1,
    ZA_STATUS_REPR_MISMATCH = 2,
    ZA_STATUS_VALUE_DEOPT = 3,
    ZA_STATUS_DEP_INVALID = 4,
    ZA_STATUS_FRAME_INELIGIBLE = 5,
    ZA_STATUS_UNSUPPORTED = 6,
    ZA_STATUS_EXCEPTION = 7,
} ZaGuardStatus;

typedef enum {
    STATE_COLD = 0,
    STATE_SPECIALIZED = 1,
    STATE_BLACKLISTED = 2,
    STATE_COMPILING = 3,
} CodeState;

/* Refcounted per-dict epoch record.
 * Eliminates cross-module collateral invalidation and ABA/dangling-pointer UB:
 * on PyDict_EVENT_DEALLOCATED, dict_ptr is cleared, epoch is incremented,
 * and the table drops its ref while SpecState/DepCheck keep their own refs until freed. */
typedef struct {
    PyObject *dict_ptr;       /* Borrowed pointer (ONLY address-compared; NULL after dealloc) */
    uint64_t epoch;           /* Per-dict monotonic epoch */
    uint32_t refcount;        /* Refs from g_dict_table + SpecStates + DepChecks */
    uint8_t watch_all;        /* 1 for builtins dicts or >32 keys / non-str keys */
    uint8_t watch_failed;     /* 1 if PyDict_Watch failed -> always treat as stale */
    uint8_t is_builtins;      /* 1 if watched as a builtins dict */
    uint8_t key_count;
    PyObject *watched_keys[MAX_WATCHED_KEYS_PER_DICT]; /* Exact str strong refs */
} DictEpoch;

typedef enum {
    DEP_DICT_EPOCH = 1,
    DEP_FUNC_CODE = 2,
    DEP_CELL_VAL = 3,
} DepKind;

typedef struct {
    uint8_t kind;
    union {
        struct {
#if EPONA_HAS_WATCHERS
            DictEpoch *epoch_ref;
#else
            PyObject *dict_owner; /* Borrowed from ent->dependencies tuple */
#endif
            uint64_t expected_epoch;
        } d;
        struct {
            PyObject *owner;      /* Borrowed from ent->dependencies tuple */
            PyObject *expected;   /* Borrowed from ent->dependencies tuple */
        } obj;
    } u;
} DepCheck;

/* Compact representation-aware PIC entry */
typedef struct {
    ZigNativeFn native_fn;      /* Direct C-ABI function pointer from Zig .so */
    ZaCtxNativeFn ctx_fn;       /* Direct C-ABI context-bound kernel (zero Python partial) */
    const void *ctx_ptr;        /* Context pointer owned by library capsule */
    PyObject *library;          /* Capsule owns dlopen handle or ctx allocation */
    PyObject *dependencies;     /* Owns referenced fn/cell/expected PyObjects for DepCheck */
    PyObject *py_callable;      /* Optional precompiled C callable (Tier 1/2 kernel) */
    PyObject *guard_types[8];   /* Strong refs to exact argument PyTypeObject*s */
    DepCheck *dep_vec;          /* Compiled fast C dependency checks (zero PyDict_GetItem) */
    uint64_t entry_hits;        /* Per-entry hit counter for MTF/LFU ordering */
    uint8_t elem_kinds[8];      /* O(1) container element representation guard (0..2) */
    uint16_t dep_count;
    uint8_t nargs;
    uint8_t check_arg_types;
    uint8_t check_elem_kinds;
    int8_t batch_guard; /* -1 set pairs, 0 ordinary, 1 + 2*op + inner for aggregation */
    uint8_t is_prefix;
} PicEntry;

/* Lazily allocated ONLY for code objects that actually specialize or reject signatures.
 * Inlines one monomorphic PicEntry; allocates poly[] only if pic_count > 1. */
typedef struct {
    uint8_t pic_count;
    uint8_t poly_cap;           /* Capacity of poly[] (entries 1..pic_count-1) */
    uint8_t guard_mask;         /* bit 0: globals, bit 1: builtins, bit 2: types, bit 3: closure */
    uint8_t closure_guard_count;
    uint8_t rejected_sig_count;
    uint16_t rej_sig_hits;        /* Consecutive rejected-sig hits while pic_count == 0 */
    PyObject *expected_globals;   /* Borrowed pointer (address-compared only) */
    PyObject *expected_builtins;  /* Borrowed pointer (address-compared only) */
    PyObject *expected_funcobj;   /* Borrowed pointer for closure cell guard */
    PyObject *expected_cell_vals[MAX_CLOSURE_GUARDS]; /* Borrowed expected cell contents */
    DictEpoch *globals_epoch;     /* Owned ref to per-globals-dict epoch */
    DictEpoch *builtins_epoch;    /* Owned ref to per-builtins-dict epoch */
    uint64_t expected_globals_ver;
    uint64_t expected_builtins_ver;
    uint64_t expected_types_ver;
    uint64_t hits;
    uint64_t guard_fails;
    uint64_t total_native_ns;
    uint64_t rejected_sigs[MAX_REJECTED_SIGS];
    PicEntry mono;              /* Inline monomorphic specialization (zero indirection) */
    PicEntry *poly;             /* NULL until polymorphic (>1 entries) */
} SpecState;

#define META_FLAG_HAS_LOOP     (1u << 0)
#define META_FLAG_LOOP_CHECKED (1u << 1)
#define META_FLAG_VC_HOOKED    (1u << 2)
#define META_FLAG_MATH_PROBE   (1u << 3)
#define META_FLAG_SMALL_BATCH  (1u << 4)
#define META_FLAG_PREFIX       (1u << 5)
#define META_FLAG_TINY_SCAN    (1u << 6)
#define META_FLAG_DEOPT_WAIT   (1u << 7)
#define PREFIX_HOT_CALLS 1024u

/* Minimal 24-byte cold metadata attached via PyUnstable_Code_SetExtra. */
typedef struct {
    uint64_t generation;
    uint32_t call_count;
    uint8_t state;
    uint8_t flags;
    uint8_t retries;
    uint8_t prefix_misses;
    SpecState *spec;            /* NULL for cold & permanently rejected code! */
} CodeMeta;

/* Zero-allocation static sentinel for statically ineligible code shapes
 * (<module>, generators, coroutines, *args/**kwargs, >8 args, unsupported opcodes/attrs). */
static CodeMeta g_ineligible_sentinel = {
    .generation = UINT64_MAX,
    .call_count = 0,
    .state = STATE_BLACKLISTED,
    .flags = 0,
    .retries = 0,
    .prefix_misses = 0,
    .spec = NULL,
};

/* Internal non-NULL sentinel returned by za_dispatch_mono / za_eval_poly_or_miss
 * to unwind their C stack frames before za_eval_frame tail-calls CPython. */
static PyObject g_fallback_marker;

#define GUARD_BIT_GLOBALS  (1u << 0)
#define GUARD_BIT_BUILTINS (1u << 1)
#define GUARD_BIT_TYPES    (1u << 2)
#define GUARD_BIT_CLOSURE  (1u << 3)

/* Telemetry levels:
 *   0 = off (skip counter/timing traffic on fast path)
 *   1 = counters only (default; zero clock_gettime calls)
 *   2 = sampled timing (1 in 64 native hits timed via clock_gettime)
 *   3 = detailed timing (every native hit timed via clock_gettime)
 */
#define TELEMETRY_OFF      0
#define TELEMETRY_COUNTERS 1
#define TELEMETRY_SAMPLED  2
#define TELEMETRY_DETAILED 3

/* =========================================================================
 * Global Hook State & Per-Namespace Event-Driven Watchers (CPython 3.12+)
 * ========================================================================= */

static Py_ssize_t g_extra_idx = -1;
static int g_hook_installed = 0;
static int g_hook_enabled = 0;
static PyInterpreterState *g_installed_interp = NULL;
static uint64_t g_runtime_generation = 1;
static uint64_t g_ovm_plan_epoch = 1;
static uint32_t g_hot_threshold = 16;
static uint32_t g_loop_threshold = 2;
static int g_profile_only = 0;
static int g_compiler_free = 0;
static int g_prepared_sequences = 0;
static int g_set_algebra = 0;
static int g_guarded_objects = 0;
static int g_record_loops = 0;
static int g_object_vm = 0;
static int g_partial_execution = 0;
static int g_telemetry_level = TELEMETRY_COUNTERS;
static uint8_t g_supported_opcode[256];

static PyObject *g_compile_callback = NULL;
static PyObject *g_math_callback = NULL;
static int json_regions = 0;

static int json_profitable(PyObject *const *args, int count) {
    PyObject *data = args[0];
    if (!data) return 0;
    Py_ssize_t n = PyUnicode_CheckExact(data) ? PyUnicode_GET_LENGTH(data)
                 : PyBytes_CheckExact(data) ? PyBytes_GET_SIZE(data) : 0;
    if (n < EP_JSON_MIN || n > EP_JSON_MAX) return 0;
    if (count == 1) return 1;
    Py_ssize_t m = args[1] ? exact_sequence_size(args[1]) : 0;
    return m > 0 && m <= 4096;
}

/* Mode-independent, bounded shape check. This is only an admission hint;
 * the Python matcher still proves the complete region and bindings. */
static int json_region_shape(PyCodeObject *code) {
    if ((code->co_argcount != 1 && code->co_argcount != 2) ||
        PyTuple_GET_SIZE(code->co_names) != 3) return 0;
    PyObject *a = PyTuple_GET_ITEM(code->co_names, 0);
    PyObject *b = PyTuple_GET_ITEM(code->co_names, 1);
    PyObject *c = PyTuple_GET_ITEM(code->co_names, 2);
    if (!PyUnicode_CheckExact(a) || !PyUnicode_CheckExact(b) || !PyUnicode_CheckExact(c))
        return 0;
    int matches =
        (PyUnicode_CompareWithASCIIString(a, "sum") == 0 &&
         PyUnicode_CompareWithASCIIString(b, "json") == 0 &&
         PyUnicode_CompareWithASCIIString(c, "loads") == 0) ||
        (PyUnicode_CompareWithASCIIString(a, "json") == 0 &&
         PyUnicode_CompareWithASCIIString(b, "loads") == 0 &&
         PyUnicode_CompareWithASCIIString(c, "sum") == 0);
    return matches && epona_sum_generator(code);
}

static int json_candidate(PyCodeObject *code) {
    return json_regions && json_region_shape(code);
}
static PyObject *g_profile_callback = NULL;
static PyObject *g_fallback_sentinel = NULL;
static PyObject *g_excluded_prefixes = NULL;

static int g_active_callbacks = 0;
static EPONA_THREAD_LOCAL int tls_in_hook_callback = 0;

static EPONA_COLD int is_in_hook_callback_slow(void) {
    return tls_in_hook_callback;
}

static inline int in_hook_callback(void) {
    if (EPONA_LIKELY(g_active_callbacks == 0)) return 0;
    return is_in_hook_callback_slow();
}

#if EPONA_HAS_WATCHERS
static int g_dict_watcher_id = -1;
static int g_type_watcher_id = -1;
#endif
#if EPONA_HAS_FUNC_WATCHERS
static int g_func_watcher_id = -1;
static int g_vc_mode = 0;
static vectorcallfunc g_default_func_vectorcall = NULL;
static PyObject *g_gc_get_objects = NULL;
#define FUNC_SLOT_TOMBSTONE ((PyFunctionObject *)(uintptr_t)1)
static PyFunctionObject **g_hooked_funcs = NULL;
static size_t g_hooked_cap = 0;
static size_t g_hooked_count = 0;
static size_t g_hooked_used = 0;
#endif
static uint64_t g_globals_version = 1;
static uint64_t g_builtins_version = 1;
static uint64_t g_types_version = 1;

/* Open-addressed hash table mapping live watched PyObject* dict -> DictEpoch* */
#define DICT_SLOT_TOMBSTONE ((DictEpoch *)(uintptr_t)1)
static DictEpoch **g_dict_table = NULL;
static size_t g_dict_table_cap = 0;
static size_t g_dict_table_count = 0;
static size_t g_dict_table_used = 0; /* count + tombstones */

/* Global telemetry counters */
static uint64_t g_total_eval_calls = 0;
static uint64_t g_total_native_hits = 0;
static uint64_t g_total_guard_fails = 0;
static uint64_t g_total_invalidations = 0;
static uint64_t g_total_compile_triggers = 0;
static uint64_t g_total_type_mismatches = 0;
static uint64_t g_total_repr_mismatches = 0;
static uint64_t g_total_value_deopts = 0;
static uint64_t g_total_dep_invalidations = 0;
static uint64_t g_total_frame_ineligible = 0;
static uint64_t g_total_exceptions = 0;
static uint64_t g_total_pic_promotions = 0;
static uint64_t g_total_sig_rejections = 0;
static uint64_t g_total_fast_kernel_matches = 0;

/* Optional code-extra storage. It neither retains code objects nor changes the
 * size or lifetime of CodeMeta. Report marks only within the active install. */
enum {
    ADMISSION_SCREENED = 1u << 0,
    ADMISSION_EXCLUDED = 1u << 1,
    ADMISSION_STATIC = 1u << 2,
    ADMISSION_COMPILER_FREE = 1u << 3,
    ADMISSION_HOOKED = 1u << 4,
    ADMISSION_CALL_SHAPE = 1u << 5,
    ADMISSION_ARGUMENT_TYPES = 1u << 6,
    ADMISSION_COMPILE = 1u << 7,
    ADMISSION_DEPENDENCY = 1u << 8,
    ADMISSION_VECTORCALL = 1u << 9,
};

typedef struct { uint64_t generation; unsigned int flags; } AdmissionTrace;

static Py_ssize_t g_admission_extra = -1;
static int g_admission_diagnostics = 0;

static EPONA_COLD void mark_admission_slow(PyCodeObject *code, unsigned int flag) {
    AdmissionTrace *trace = NULL;
    if (PyErr_Occurred()) return;
    if (epona_code_get_extra((PyObject *)code, g_admission_extra, (void **)&trace) < 0) {
        PyErr_Clear();
        return;
    }
    if (!trace) {
        trace = calloc(1, sizeof(*trace));
        if (!trace) return;
        if (epona_code_set_extra((PyObject *)code, g_admission_extra, trace) < 0) {
            free(trace);
            PyErr_Clear();
            return;
        }
    }
    if (trace->generation != g_runtime_generation) {
        trace->generation = g_runtime_generation;
        trace->flags = 0;
    }
    trace->flags |= flag;
}

static inline void mark_admission(PyCodeObject *code, unsigned int flag) {
    if (EPONA_UNLIKELY(g_admission_diagnostics)) mark_admission_slow(code, flag);
}

static inline void dict_epoch_incref(DictEpoch *de) {
    if (de) de->refcount++;
}

static void dict_epoch_decref(DictEpoch *de) {
    if (!de) return;
    if (--de->refcount == 0) {
        for (uint8_t i = 0; i < de->key_count; i++) {
            Py_XDECREF(de->watched_keys[i]);
        }
        free(de);
    }
}

#if EPONA_HAS_WATCHERS
static inline size_t dict_ptr_hash(PyObject *d) {
    uint64_t x = (uint64_t)(uintptr_t)d;
    x = (x >> 4) * 11400714819323198485ULL;
    return (size_t)(x ^ (x >> 32));
}

static DictEpoch *dict_table_find(PyObject *dict) {
    if (!g_dict_table || g_dict_table_cap == 0) return NULL;
    size_t mask = g_dict_table_cap - 1;
    size_t idx = dict_ptr_hash(dict) & mask;
    for (size_t probe = 0; probe < g_dict_table_cap; probe++) {
        DictEpoch *slot = g_dict_table[(idx + probe) & mask];
        if (slot == NULL) return NULL;
        if (slot != DICT_SLOT_TOMBSTONE && slot->dict_ptr == dict) {
            return slot;
        }
    }
    return NULL;
}

static int dict_table_rehash(size_t new_cap) {
    DictEpoch **new_tbl = (DictEpoch **)calloc(new_cap, sizeof(DictEpoch *));
    if (!new_tbl) return -1;
    size_t mask = new_cap - 1;
    size_t count = 0;
    if (g_dict_table) {
        for (size_t i = 0; i < g_dict_table_cap; i++) {
            DictEpoch *e = g_dict_table[i];
            if (e != NULL && e != DICT_SLOT_TOMBSTONE) {
                size_t idx = dict_ptr_hash(e->dict_ptr) & mask;
                while (new_tbl[idx] != NULL) {
                    idx = (idx + 1) & mask;
                }
                new_tbl[idx] = e;
                count++;
            }
        }
        free(g_dict_table);
    }
    g_dict_table = new_tbl;
    g_dict_table_cap = new_cap;
    g_dict_table_count = count;
    g_dict_table_used = count;
    return 0;
}

static DictEpoch *dict_table_get_or_create(PyObject *dict, int is_builtins) {
    DictEpoch *existing = dict_table_find(dict);
    if (existing) {
        if (is_builtins) {
            existing->is_builtins = 1;
            existing->watch_all = 1;
        }
        return existing;
    }
    if (g_dict_table_cap == 0 || (g_dict_table_used + 1) * 10 >= g_dict_table_cap * 6) {
        size_t next_cap = g_dict_table_cap == 0 ? 64 : (g_dict_table_count * 2 >= g_dict_table_cap ? g_dict_table_cap * 2 : g_dict_table_cap);
        if (dict_table_rehash(next_cap) < 0) return NULL;
    }
    DictEpoch *de = (DictEpoch *)calloc(1, sizeof(DictEpoch));
    if (!de) return NULL;
    de->dict_ptr = dict;
    de->epoch = 1;
    de->refcount = 1; /* Table owns 1 ref until PyDict_EVENT_DEALLOCATED */
    de->is_builtins = (uint8_t)(is_builtins ? 1 : 0);
    de->watch_all = (uint8_t)(is_builtins ? 1 : 0);

    if (g_dict_watcher_id < 0 || PyDict_Watch(g_dict_watcher_id, dict) < 0) {
        if (PyErr_Occurred()) PyErr_Clear();
        de->watch_failed = 1;
    }

    size_t mask = g_dict_table_cap - 1;
    size_t idx = dict_ptr_hash(dict) & mask;
    while (g_dict_table[idx] != NULL && g_dict_table[idx] != DICT_SLOT_TOMBSTONE) {
        idx = (idx + 1) & mask;
    }
    if (g_dict_table[idx] == NULL) g_dict_table_used++;
    g_dict_table[idx] = de;
    g_dict_table_count++;
    return de;
}

static void dict_table_remove_on_dealloc(PyObject *dict) {
    if (!g_dict_table || g_dict_table_cap == 0) return;
    size_t mask = g_dict_table_cap - 1;
    size_t idx = dict_ptr_hash(dict) & mask;
    for (size_t probe = 0; probe < g_dict_table_cap; probe++) {
        size_t pos = (idx + probe) & mask;
        DictEpoch *slot = g_dict_table[pos];
        if (slot == NULL) return;
        if (slot != DICT_SLOT_TOMBSTONE && slot->dict_ptr == dict) {
            g_dict_table[pos] = DICT_SLOT_TOMBSTONE;
            g_dict_table_count--;
            slot->epoch++;
            slot->dict_ptr = NULL;
            dict_epoch_decref(slot);
            return;
        }
    }
}

static void dict_epoch_add_key(DictEpoch *de, PyObject *key) {
    if (!de || de->watch_all) return;
    if (!PyUnicode_CheckExact(key)) {
        de->watch_all = 1;
        return;
    }
    Py_ssize_t klen = PyUnicode_GET_LENGTH(key);
    for (uint8_t i = 0; i < de->key_count; i++) {
        PyObject *ek = de->watched_keys[i];
        if (ek == key || (PyUnicode_GET_LENGTH(ek) == klen && PyUnicode_Compare(ek, key) == 0)) {
            return;
        }
    }
    if (de->key_count >= MAX_WATCHED_KEYS_PER_DICT) {
        de->watch_all = 1;
        return;
    }
    de->watched_keys[de->key_count++] = Py_NewRef(key);
}

static inline int dict_epoch_matches_key(const DictEpoch *de, PyObject *key) {
    if (de->watch_all) return 1;
    if (key == NULL) return 1;
    if (!PyUnicode_CheckExact(key)) return 1;
    Py_ssize_t klen = PyUnicode_GET_LENGTH(key);
    for (uint8_t i = 0; i < de->key_count; i++) {
        PyObject *ek = de->watched_keys[i];
        if (ek == key) return 1;
        if (PyUnicode_GET_LENGTH(ek) == klen && PyUnicode_Compare(ek, key) == 0) return 1;
    }
    return 0;
}
#endif /* EPONA_HAS_WATCHERS */

static inline PicEntry *spec_pic_entry(SpecState *spec, int idx) {
    return (idx == 0) ? &spec->mono : &spec->poly[idx - 1];
}

static void close_library(PyObject *capsule) {
    void *ptr = PyCapsule_GetPointer(capsule, "epona.library");
    if (ptr) epona_dlclose(ptr);
}

/* Fast O(N_deps) C dependency vector check: zero PyDict_GetItem, zero tuple/type dispatch! */
static inline int entry_deps_valid(const PicEntry *ent) {
    uint16_t n = ent->dep_count;
    if (EPONA_LIKELY(n == 0)) return 1;
    const DepCheck *deps = ent->dep_vec;
    for (uint16_t i = 0; i < n; i++) {
        const DepCheck *d = &deps[i];
        if (d->kind == DEP_DICT_EPOCH) {
#if EPONA_HAS_WATCHERS
            if (EPONA_UNLIKELY(d->u.d.epoch_ref->watch_failed ||
                               d->u.d.epoch_ref->epoch != d->u.d.expected_epoch)) {
                return 0;
            }
#else
            uint64_t cur_ver = ((PyDictObject *)d->u.d.dict_owner)->ma_version_tag;
            if (EPONA_UNLIKELY(cur_ver == 0 || cur_ver != d->u.d.expected_epoch)) {
                return 0;
            }
#endif
        } else if (d->kind == DEP_FUNC_CODE) {
            if (EPONA_UNLIKELY(PyFunction_GET_CODE(d->u.obj.owner) != d->u.obj.expected)) {
                return 0;
            }
        } else { /* DEP_CELL_VAL */
            if (EPONA_UNLIKELY(PyCell_GET(d->u.obj.owner) != d->u.obj.expected)) {
                return 0;
            }
        }
    }
    return 1;
}

static void clear_entry(PicEntry *entry) {
    if (entry->dep_vec) {
#if EPONA_HAS_WATCHERS
        for (uint16_t i = 0; i < entry->dep_count; i++) {
            if (entry->dep_vec[i].kind == DEP_DICT_EPOCH) {
                dict_epoch_decref(entry->dep_vec[i].u.d.epoch_ref);
            }
        }
#endif
        free(entry->dep_vec);
        entry->dep_vec = NULL;
    }
    entry->dep_count = 0;
    Py_CLEAR(entry->library);
    Py_CLEAR(entry->dependencies);
    Py_CLEAR(entry->py_callable);
    for (int j = 0; j < 8; j++) {
        Py_CLEAR(entry->guard_types[j]);
        entry->elem_kinds[j] = ELEM_KIND_ANY;
    }
    entry->native_fn = NULL;
    entry->ctx_fn = NULL;
    entry->ctx_ptr = NULL;
    entry->is_prefix = 0;
    g_ovm_plan_epoch++;
    entry->entry_hits = 0;
    entry->nargs = 0;
    entry->check_arg_types = 0;
    entry->check_elem_kinds = 0;
}

static void free_spec_state(SpecState *spec) {
    if (!spec) return;
    for (int i = 0; i < spec->pic_count; i++) {
        clear_entry(spec_pic_entry(spec, i));
    }
    dict_epoch_decref(spec->globals_epoch);
    dict_epoch_decref(spec->builtins_epoch);
    free(spec->poly);
    free(spec);
}

static void reset_code_meta(CodeMeta *meta) {
    if (!meta || meta == &g_ineligible_sentinel) return;
    if (meta->spec) {
        free_spec_state(meta->spec);
        meta->spec = NULL;
    }
    uint8_t flags = meta->flags;
    meta->generation = g_runtime_generation;
    meta->call_count = 0;
    meta->state = STATE_COLD;
    meta->flags = flags & ~(META_FLAG_MATH_PROBE | META_FLAG_SMALL_BATCH | META_FLAG_TINY_SCAN | META_FLAG_DEOPT_WAIT);
    meta->retries = 0;
    meta->prefix_misses = 0;
}

static inline uint64_t now_ns(void) {
    return epona_now_ns();
}

#if EPONA_HAS_WATCHERS
/* Pure C dict watcher: ZERO arbitrary Python execution, ZERO allocations,
 * per-namespace isolation (zero collateral invalidations across modules). */
static int dict_watch_callback(PyDict_WatchEvent event, PyObject *dict, PyObject *key, PyObject *new_value) {
    (void)new_value;
    if (event != PyDict_EVENT_ADDED && event != PyDict_EVENT_MODIFIED &&
        event != PyDict_EVENT_DELETED && event != PyDict_EVENT_CLEARED &&
        event != PyDict_EVENT_CLONED && event != PyDict_EVENT_DEALLOCATED) {
        return 0;
    }
    if (event == PyDict_EVENT_DEALLOCATED) {
        dict_table_remove_on_dealloc(dict);
        return 0;
    }
    DictEpoch *de = dict_table_find(dict);
    if (!de) return 0;

    if (event == PyDict_EVENT_CLEARED || event == PyDict_EVENT_CLONED ||
        dict_epoch_matches_key(de, key)) {
        de->epoch++;
        if (de->is_builtins) g_builtins_version++;
        else g_globals_version++;
        g_total_invalidations++;
    }
    return 0;
}

static int type_watch_callback(PyTypeObject *type) {
    (void)type;
    g_types_version++;
    g_total_invalidations++;
    return 0;
}
#endif /* EPONA_HAS_WATCHERS */

static void code_extra_free(void *ptr) {
    if (!ptr || ptr == (void *)&g_ineligible_sentinel) return;
    CodeMeta *meta = (CodeMeta *)ptr;
    if (meta->spec) {
        free_spec_state(meta->spec);
    }
    free(meta);
}

static int is_excluded_module(PyObject *mod_obj) {
    if (g_excluded_prefixes == NULL || mod_obj == NULL ||
        !PyUnicode_CheckExact(mod_obj) || !PyUnicode_IS_ASCII(mod_obj)) {
        return 0;
    }
    Py_ssize_t mlen = PyUnicode_GET_LENGTH(mod_obj);
    const char *m = (const char *)PyUnicode_1BYTE_DATA(mod_obj);
    Py_ssize_t n = PyTuple_GET_SIZE(g_excluded_prefixes);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *pobj = PyTuple_GET_ITEM(g_excluded_prefixes, i);
        if (!PyUnicode_CheckExact(pobj) || !PyUnicode_IS_ASCII(pobj)) continue;
        Py_ssize_t plen = PyUnicode_GET_LENGTH(pobj);
        if (mlen >= plen && (mlen == plen || m[plen] == '.')) {
            const char *p = (const char *)PyUnicode_1BYTE_DATA(pobj);
            if (memcmp(m, p, (size_t)plen) == 0) {
                return 1;
            }
        }
    }
    return 0;
}

static inline int is_frozen_code(PyCodeObject *code) {
    PyObject *fn = code ? code->co_filename : NULL;
    if (fn != NULL && PyUnicode_CheckExact(fn) && PyUnicode_IS_ASCII(fn) &&
        PyUnicode_GET_LENGTH(fn) >= 8 &&
        memcmp(PyUnicode_1BYTE_DATA(fn), "<frozen ", 8) == 0) {
        return 1;
    }
    return 0;
}

static PyObject *za_func_vectorcall(PyObject *callable, PyObject *const *args, size_t nargsf, PyObject *kwnames);

#include "partial_312.h"
#include "record_loop.h"
static void ensure_watchers(void);
#include "object_vm.h"
#include "dataclass_fast.h"
#include "csv_fast.h"

static inline int object_vm_candidate(PyCodeObject *code) {
#if EPONA_PY_312
    if (!g_object_vm || is_frozen_code(code) ||
        code->co_argcount > 8 || code->co_kwonlyargcount ||
        code->co_ncellvars || code->co_nfreevars > 16 || code->co_nlocals > 28 ||
        Py_SIZE(code) < 4 || Py_SIZE(code) > 1024 ||
        PyBytes_GET_SIZE(code->co_exceptiontable) ||
        (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                           CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS)))
        return 0;
    if (code->co_name && PyUnicode_Check(code->co_name) &&
        PyUnicode_GET_LENGTH(code->co_name) > 0 &&
        PyUnicode_READ_CHAR(code->co_name, 0) == '<')
        return 0;
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    Py_ssize_t n = Py_SIZE(code);
    int has_loop = 0;
    int has_attr = 0;
    for (Py_ssize_t i = 0; i < n;) {
        int op = _PyOpcode_Deopt[units[i].op.code];
        switch (op) {
            case FOR_ITER:
            case JUMP_BACKWARD:
            case JUMP_BACKWARD_NO_INTERRUPT:
                has_loop = 1;
                break;
            case LOAD_ATTR:
            case STORE_ATTR:
                has_attr = 1;
                break;
            case RESUME: case NOP: case EXTENDED_ARG:
            case COPY_FREE_VARS: case LOAD_DEREF:
            case POP_TOP: case COPY: case SWAP:
            case PUSH_NULL: case LOAD_CONST: case LOAD_FAST: case LOAD_FAST_CHECK:
            case STORE_FAST: case LOAD_GLOBAL: case STORE_GLOBAL:
            case BINARY_OP: case UNARY_NOT: case UNARY_NEGATIVE: case UNARY_INVERT:
            case COMPARE_OP: case IS_OP: case CONTAINS_OP:
            case BINARY_SUBSCR: case STORE_SUBSCR: case BINARY_SLICE:
            case BUILD_LIST: case BUILD_TUPLE: case BUILD_MAP: case BUILD_CONST_KEY_MAP:
            case MAP_ADD: case LIST_APPEND:
            case UNPACK_SEQUENCE: case GET_ITER: case END_FOR:
            case JUMP_FORWARD:
            case POP_JUMP_IF_FALSE: case POP_JUMP_IF_TRUE:
            case POP_JUMP_IF_NONE: case POP_JUMP_IF_NOT_NONE:
            case CALL: case RETURN_VALUE: case RETURN_CONST:
            case LOAD_ASSERTION_ERROR: case RAISE_VARARGS:
                break;
            default:
                return 0;
        }
        i += 1 + _PyOpcode_Caches[op];
    }
    /* Non-loop callees called from an active Object VM loop are compiled on
     * demand inside ovm_get_or_compile_plan without crossing CPython->C on
     * every call. Top-level entry from CPython requires a loop (or explicit
     * low hot_threshold for unit tests) to amortize vectorcall entry cost. */
    return has_loop || (g_hot_threshold < 16 && has_attr);
#else
    (void)code;
    return 0;
#endif
}

static inline int record_candidate(PyCodeObject *code) {
#if EPONA_PY_312
    if (!g_record_loops || code->co_argcount != 1 || code->co_kwonlyargcount ||
        code->co_ncellvars || code->co_nfreevars || Py_SIZE(code) < 10 || Py_SIZE(code) > 192 ||
        code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                          CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS)) return 0;
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    int op1 = _PyOpcode_Deopt[units[1].op.code];
    Py_ssize_t exc_sz = PyBytes_GET_SIZE(code->co_exceptiontable);
    if (exc_sz > 0) {
        /* PEP 709 inlined dict/list comprehension: tiny cleanup handler + MAP_ADD/LIST_APPEND. */
        if (exc_sz > 16 || op1 != LOAD_FAST) return 0;
        for (Py_ssize_t i = 2; i < Py_SIZE(code);) {
            int op = _PyOpcode_Deopt[units[i].op.code];
            if (op == MAP_ADD || op == LIST_APPEND)
                return epona_code_likely_has_loop(code);
            i += 1 + _PyOpcode_Caches[op];
        }
        return 0;
    }
    if (op1 == LOAD_GLOBAL) {
        if (!epona_code_has_sum_name(code)) return 0;
        if (epona_code_likely_has_loop(code)) return 1;
        for (Py_ssize_t i = 2; i < Py_SIZE(code);) {
            int op = _PyOpcode_Deopt[units[i].op.code];
            if (op == MAKE_FUNCTION) return 1;
            i += 1 + _PyOpcode_Caches[op];
        }
        return 0;
    }
    if (op1 != LOAD_CONST) return 0;
    int has_make_fn = 0;
    for (Py_ssize_t i = 2; i < Py_SIZE(code);) {
        int op = _PyOpcode_Deopt[units[i].op.code];
        if (op == LOAD_ATTR || op == BINARY_SUBSCR || op == UNPACK_SEQUENCE)
            return epona_code_likely_has_loop(code);
        if (op == MAKE_FUNCTION) has_make_fn = 1;
        i += 1 + _PyOpcode_Caches[op];
    }
    if (has_make_fn && epona_code_has_sum_name(code)) return 1;
#endif
    return 0;
}

static int guarded_object_candidate(PyCodeObject *code) {
    return g_guarded_objects && epona_object_lookup_candidate(code);
}

static int convolve_packed_candidate(PyCodeObject *code) {
    if (code->co_argcount != 2 || code->co_kwonlyargcount != 0 || Py_SIZE(code) > 384)
        return 0;
    PyObject *names = code->co_names;
    if (!names || !PyTuple_Check(names) || PyTuple_GET_SIZE(names) != 6)
        return 0;
    PyObject *n3 = PyTuple_GET_ITEM(names, 3);
    return PyUnicode_Check(n3) && PyUnicode_CompareWithASCIIString(n3, "MPZ") == 0;
}

static int screen_code(PyCodeObject *code, int *has_loop) {
    if (guarded_object_candidate(code) || prefix_candidate(code)) {
        *has_loop = 0;
        return 1;
    }
    if (g_math_callback && (epona_sum_generator(code) || convolve_packed_candidate(code))) {
        *has_loop = 1;
        return 1;
    }
    if (epona_code_static_screen(code, g_supported_opcode, has_loop)) {
        return 1;
    }
    if (record_candidate(code) || (g_math_callback && epona_groupby_candidate(code))) {
        *has_loop = 1;
        return 1;
    }
    if (object_vm_candidate(code)) {
        *has_loop = epona_code_likely_has_loop(code);
        return 1;
    }
    return 0;
}

static int is_i64_pair_seq(PyObject *seq) {
    if (!seq) return 0;
    int is_list = PyList_CheckExact(seq);
    if (!is_list && !PyTuple_CheckExact(seq)) return 0;
    Py_ssize_t n = is_list ? PyList_GET_SIZE(seq) : PyTuple_GET_SIZE(seq);
    if (n <= 0) return 0;
    PyObject *e0 = is_list ? PyList_GET_ITEM(seq, 0) : PyTuple_GET_ITEM(seq, 0);
    int p_list = PyList_CheckExact(e0);
    if (!p_list && !PyTuple_CheckExact(e0)) return 0;
    Py_ssize_t plen = p_list ? PyList_GET_SIZE(e0) : PyTuple_GET_SIZE(e0);
    if (plen != 2) return 0;
    PyObject *a = p_list ? PyList_GET_ITEM(e0, 0) : PyTuple_GET_ITEM(e0, 0);
    PyObject *b = p_list ? PyList_GET_ITEM(e0, 1) : PyTuple_GET_ITEM(e0, 1);
    if (Py_TYPE(a) != &PyLong_Type || Py_TYPE(b) != &PyLong_Type) return 0;
    int ov0 = 0, ov1 = 0;
    (void)PyLong_AsLongLongAndOverflow(a, &ov0);
    (void)PyLong_AsLongLongAndOverflow(b, &ov1);
    if (ov0 != 0 || ov1 != 0) {
        if (PyErr_Occurred()) PyErr_Clear();
        return 0;
    }
    return 1;
}

static int args_can_be_observed(PyCodeObject *code, PyObject *const *args, int nargs) {
    if (nargs == 1 && record_candidate(code) && args[0] && exact_sequence_size(args[0]) >= 128)
        return 1;
    if (object_vm_candidate(code))
        return 1;
    if (json_candidate(code) && nargs == code->co_argcount) return json_profitable(args,nargs);
    if (nargs == 1 && args[0] && exact_sequence_size(args[0]) >= 0 && epona_two_iterators(code))
        return 1;
    if (nargs == 1 && args[0] &&
        (epona_scan_relational_candidate(code) || epona_groupby_candidate(code)) &&
        is_i64_pair_seq(args[0]))
        return 1;
    if (nargs == 3 && args[0] && args[1] && args[2] &&
        exact_sequence_size(args[0]) >= 0 && exact_sequence_size(args[1]) >= 0 &&
        ((exact_sequence_size(args[2]) >= 0 && epona_sum_generator(code)) ||
         (PyLong_CheckExact(args[2]) && (epona_two_iterators(code) || epona_sum_generator(code))))) return 1;
    if ((nargs == 1 || (nargs == 2 && args[0])) && args[nargs-1] &&
        single_size(args[nargs-1]) >= 0 && epona_sum_generator(code)) return 1;
    if (nargs == 2 && guarded_object_candidate(code)) return 1;
    if (nargs == 2 && args[0] && args[1] &&
        exact_sequence_size(args[0]) >= 0 && exact_sequence_size(args[1]) >= 0 &&
        (epona_two_iterators(code) || epona_sum_generator(code) || convolve_packed_candidate(code))) return 1;
    if (nargs == 2 && args[0] && args[1] && epona_scan_relational_candidate(code) &&
        exact_sequence_size(args[0]) > 0 && is_i64_pair_seq(args[1])) return 1;
    if (g_set_algebra && nargs == 2 && args[0] && args[1] &&
        exact_sequence_size(args[0]) > 0 && exact_sequence_size(args[1]) >= 16 &&
        PyAnySet_CheckExact(set_row_at(args[0], PyList_CheckExact(args[0]), 0))) return 1;
    for (int a = 0; a < nargs; a++) {
        PyObject *v = args[a];
        if (v == NULL) return 0;
        PyTypeObject *tp = Py_TYPE(v);
        if (g_prepared_sequences && tp == &PyFunction_Type) continue;
        if (tp == &PyBool_Type || tp == &PyFloat_Type ||
            tp == &PyBytes_Type || tp == &PyByteArray_Type ||
            tp == &PyRange_Type || v == Py_None) {
            continue;
        }
        if (tp == &PyLong_Type) {
            int ov = 0;
            (void)PyLong_AsLongLongAndOverflow(v, &ov);
            if (ov != 0) {
                if (PyErr_Occurred()) PyErr_Clear();
                return 0;
            }
            continue;
        }
        if (tp == &PyUnicode_Type) {
            if (!PyUnicode_IS_ASCII(v)) return 0;
            continue;
        }
        if (tp == &PyList_Type || tp == &PyTuple_Type) {
            int is_list = (tp == &PyList_Type);
            Py_ssize_t n = is_list ? PyList_GET_SIZE(v) : PyTuple_GET_SIZE(v);
            if (n == 0) return 0;
            PyObject *e0 = is_list ? PyList_GET_ITEM(v, 0) : PyTuple_GET_ITEM(v, 0);
            PyTypeObject *etp = Py_TYPE(e0);
#if EPONA_PY_312
            if (nargs == 1 && etp == &PyDict_Type &&
                n >= EPONA_MIN_RECORD_ROWS && n <= EPONA_MAX_RECORD_ROWS &&
                code->co_nfreevars == 0 && Py_SIZE(code) <= 256) continue;
#endif
            Py_ssize_t limit = n < 16 ? n : 16;
            if (!is_list && n == 2 && etp == &PyLong_Type) {
                PyObject *e1 = PyTuple_GET_ITEM(v, 1);
                PyTypeObject *e1tp = Py_TYPE(e1);
                if (e1tp == &PyList_Type || e1tp == &PyTuple_Type) {
                    int ov0 = 0;
                    (void)PyLong_AsLongLongAndOverflow(e0, &ov0);
                    if (ov0 != 0) {
                        if (PyErr_Occurred()) PyErr_Clear();
                        return 0;
                    }
                    int s_is_list = (e1tp == &PyList_Type);
                    Py_ssize_t sn = s_is_list ? PyList_GET_SIZE(e1) : PyTuple_GET_SIZE(e1);
                    if (sn == 0) return 0;
                    PyObject *se0 = s_is_list ? PyList_GET_ITEM(e1, 0) : PyTuple_GET_ITEM(e1, 0);
                    PyTypeObject *setp = Py_TYPE(se0);
                    Py_ssize_t slimit = sn < 16 ? sn : 16;
                    if (setp == &PyFloat_Type) {
                        for (Py_ssize_t i = 1; i < slimit; i++) {
                            PyObject *si = s_is_list ? PyList_GET_ITEM(e1, i) : PyTuple_GET_ITEM(e1, i);
                            if (Py_TYPE(si) != &PyFloat_Type) return 0;
                        }
                        continue;
                    }
                    if (s_is_list && setp == &PyLong_Type) {
                        for (Py_ssize_t i = 0; i < slimit; i++) {
                            PyObject *si = PyList_GET_ITEM(e1, i);
                            if (Py_TYPE(si) != &PyLong_Type) return 0;
                            int ov = 0;
                            (void)PyLong_AsLongLongAndOverflow(si, &ov);
                            if (ov != 0) {
                                if (PyErr_Occurred()) PyErr_Clear();
                                return 0;
                            }
                        }
                        continue;
                    }
                    return 0;
                }
            }
            if (etp == &PyLong_Type) {
                for (Py_ssize_t i = 0; i < limit; i++) {
                    PyObject *ei = is_list ? PyList_GET_ITEM(v, i) : PyTuple_GET_ITEM(v, i);
                    if (Py_TYPE(ei) != &PyLong_Type) return 0;
                    int ov = 0;
                    (void)PyLong_AsLongLongAndOverflow(ei, &ov);
                    if (ov != 0) {
                        if (PyErr_Occurred()) PyErr_Clear();
                        return 0;
                    }
                }
                continue;
            }
            if (etp == &PyFloat_Type) {
                for (Py_ssize_t i = 1; i < limit; i++) {
                    PyObject *ei = is_list ? PyList_GET_ITEM(v, i) : PyTuple_GET_ITEM(v, i);
                    if (Py_TYPE(ei) != &PyFloat_Type) return 0;
                }
                continue;
            }
            return 0;
        }
        return 0;
    }
    return 1;
}

static EPONA_NOINLINE int guards_valid_parts(
    const SpecState *spec,
    PyObject *f_globals,
    PyObject *f_builtins,
    PyObject *funcobj
) {
    uint8_t mask = spec->guard_mask;
    if ((mask & GUARD_BIT_GLOBALS) != 0) {
#if EPONA_HAS_WATCHERS
        const DictEpoch *ge = spec->globals_epoch;
        if (spec->expected_globals != f_globals ||
            ge == NULL || ge->watch_failed ||
            ge->epoch != spec->expected_globals_ver) {
            return 0;
        }
#else
        if (spec->expected_globals != f_globals ||
            f_globals == NULL || !PyDict_CheckExact(f_globals) ||
            ((PyDictObject *)f_globals)->ma_version_tag == 0 ||
            ((PyDictObject *)f_globals)->ma_version_tag != spec->expected_globals_ver) {
            return 0;
        }
#endif
    }
    if ((mask & GUARD_BIT_BUILTINS) != 0) {
#if EPONA_HAS_WATCHERS
        const DictEpoch *be = spec->builtins_epoch;
        if (spec->expected_builtins != f_builtins ||
            be == NULL || be->watch_failed ||
            be->epoch != spec->expected_builtins_ver) {
            return 0;
        }
#else
        if (spec->expected_builtins != f_builtins ||
            f_builtins == NULL || !PyDict_CheckExact(f_builtins) ||
            ((PyDictObject *)f_builtins)->ma_version_tag == 0 ||
            ((PyDictObject *)f_builtins)->ma_version_tag != spec->expected_builtins_ver) {
            return 0;
        }
#endif
    }
    if ((mask & GUARD_BIT_TYPES) != 0) {
#if EPONA_HAS_WATCHERS
        if (spec->expected_types_ver != g_types_version) {
            return 0;
        }
#else
        return 0;
#endif
    }
    if ((mask & GUARD_BIT_CLOSURE) != 0) {
        if (spec->expected_funcobj != funcobj || funcobj == NULL || !PyFunction_Check(funcobj)) {
            return 0;
        }
        PyObject *closure = PyFunction_GetClosure(funcobj);
        if (!closure || !PyTuple_Check(closure) ||
            PyTuple_GET_SIZE(closure) < spec->closure_guard_count) {
            return 0;
        }
        for (int i = 0; i < spec->closure_guard_count; i++) {
            PyObject *cell = PyTuple_GET_ITEM(closure, i);
            if (!PyCell_Check(cell) || PyCell_GET(cell) != spec->expected_cell_vals[i]) {
                return 0;
            }
        }
    }
    return 1;
}

static inline int guards_valid(const SpecState *spec, const _PyInterpreterFrame *frame) {
    if (EPONA_LIKELY(spec->guard_mask == 0)) return 1;
    return guards_valid_parts(spec, frame->f_globals, frame->f_builtins, epona_frame_get_funcobj(frame));
}

static inline int guards_valid_func(const SpecState *spec, PyFunctionObject *func) {
    if (EPONA_LIKELY(spec->guard_mask == 0)) return 1;
    return guards_valid_parts(spec, func->func_globals, func->func_builtins, (PyObject *)func);
}

static PyObject *za_eval_frame(PyThreadState *tstate, _PyInterpreterFrame *frame, int throwflag);
static EPONA_COLD int za_try_fast_match_attach(
    PyCodeObject *code,
    CodeMeta *meta,
    PyObject *const *args,
    int nargs,
    PyObject *f_globals,
    PyObject *f_builtins
);

/* O(1) signature representation tag (cold/miss/reject path only). */
static inline uint8_t obj_sig_repr_tag(PyObject *lv) {
    PyTypeObject *tp = Py_TYPE(lv);
    if (tp == &PyLong_Type) {
        int ov = 0;
        (void)PyLong_AsLongLongAndOverflow(lv, &ov);
        if (ov != 0) {
            if (PyErr_Occurred()) PyErr_Clear();
            return ELEM_KIND_OTHER;
        }
        return ELEM_KIND_INT;
    }
    if (tp == &PyUnicode_Type) {
        return PyUnicode_IS_ASCII(lv) ? ELEM_KIND_INT : ELEM_KIND_OTHER;
    }
    if (tp == &PyList_Type) {
        Py_ssize_t n = PyList_GET_SIZE(lv);
        if (n == 0) return ELEM_KIND_ANY;
        PyObject *e0 = PyList_GET_ITEM(lv, 0);
        PyTypeObject *etp = Py_TYPE(e0);
        if (etp == &PyLong_Type) {
            int ov = 0;
            (void)PyLong_AsLongLongAndOverflow(e0, &ov);
            if (ov != 0) {
                if (PyErr_Occurred()) PyErr_Clear();
                return ELEM_KIND_OTHER;
            }
            return ELEM_KIND_INT;
        }
        if (etp == &PyFloat_Type) return ELEM_KIND_FLOAT;
        return ELEM_KIND_OTHER;
    }
    if (tp == &PyTuple_Type) {
        Py_ssize_t n = PyTuple_GET_SIZE(lv);
        if (n == 0) return ELEM_KIND_ANY;
        PyObject *e0 = PyTuple_GET_ITEM(lv, 0);
        PyTypeObject *etp = Py_TYPE(e0);
        if (etp == &PyLong_Type) {
            int ov = 0;
            (void)PyLong_AsLongLongAndOverflow(e0, &ov);
            if (ov != 0) {
                if (PyErr_Occurred()) PyErr_Clear();
                return ELEM_KIND_OTHER;
            }
            if (n == 2) {
                PyObject *e1 = PyTuple_GET_ITEM(lv, 1);
                PyTypeObject *e1tp = Py_TYPE(e1);
                if (e1tp == &PyList_Type && PyList_GET_SIZE(e1) > 0) {
                    PyTypeObject *s0 = Py_TYPE(PyList_GET_ITEM(e1, 0));
                    if (s0 == &PyFloat_Type) return ELEM_KIND_TUP2_I64_LIST_F64;
                    if (s0 == &PyLong_Type) return ELEM_KIND_TUP2_I64_LIST_I64;
                    return ELEM_KIND_OTHER;
                }
                if (e1tp == &PyTuple_Type && PyTuple_GET_SIZE(e1) > 0) {
                    PyTypeObject *s0 = Py_TYPE(PyTuple_GET_ITEM(e1, 0));
                    if (s0 == &PyFloat_Type) return ELEM_KIND_TUP2_I64_TUPLE_F64;
                    return ELEM_KIND_OTHER;
                }
            }
            return ELEM_KIND_INT;
        }
        if (etp == &PyFloat_Type) return ELEM_KIND_FLOAT;
        return ELEM_KIND_OTHER;
    }
    return ELEM_KIND_ANY;
}

static uint64_t compute_sig_hash(PyObject *const *items, int nargs) {
    uint64_t h = 14695981039346656037ULL ^ (uint64_t)(unsigned int)nargs;
    for (int i = 0; i < nargs; i++) {
        PyObject *lv = items[i];
        uint64_t tp_bits = lv ? (uint64_t)(uintptr_t)Py_TYPE(lv) : 0ULL;
        uint64_t tag = lv ? (uint64_t)obj_sig_repr_tag(lv) : 0xFFULL;
        h ^= tp_bits;
        h *= 1099511628211ULL;
        h ^= tag;
        h *= 1099511628211ULL;
    }
    return h ? h : 1ULL;
}

static inline int sig_is_rejected(const SpecState *spec, uint64_t sig_hash) {
    if (!spec || spec->rejected_sig_count == 0) return 0;
    for (int i = 0; i < spec->rejected_sig_count; i++) {
        if (spec->rejected_sigs[i] == sig_hash) return 1;
    }
    return 0;
}

static EPONA_COLD void reject_sig_internal(CodeMeta *meta, PyObject *const *items, int nargs) {
    if (!meta || meta == &g_ineligible_sentinel) return;
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) return;
    }
    SpecState *spec = meta->spec;
    if (nargs > 8) nargs = 8;
    uint64_t sh = compute_sig_hash(items, nargs);
    g_total_sig_rejections++;
    if (!sig_is_rejected(spec, sh)) {
        if (spec->rejected_sig_count < MAX_REJECTED_SIGS) {
            spec->rejected_sigs[spec->rejected_sig_count++] = sh;
        } else {
            if (spec->pic_count == 0) {
                free_spec_state(spec);
                meta->spec = NULL;
                meta->state = STATE_BLACKLISTED;
                return;
            }
            spec->rejected_sigs[MAX_REJECTED_SIGS - 1] = sh;
        }
    }
    meta->state = (spec->pic_count > 0) ? STATE_SPECIALIZED : STATE_COLD;
}

/* A failed probe only defers to ordinary hot admission. It must never
 * force a speculative lift, VM or JIT compilation on the first call. */
typedef enum { MATH_NORMAL, MATH_WAIT, MATH_NOW } MathAdmission;

static MathAdmission math_admission(PyCodeObject *code, CodeMeta *meta, PyObject *const *args) {
    if (!g_math_callback || (Py_SIZE(code) > 256 && !convolve_packed_candidate(code)) ||
        (code->co_argcount && !args[0])) return MATH_NORMAL;
#if EPONA_PY_312
    /* Keep the existing size probe alive for initially unprofitable shapes.
     * Only the Python witness can admit a plan. Never hash a size as a type. */
    if (!g_experimental_semantics && code->co_argcount >= 2 && args[1]) {
        Py_ssize_t names = PyTuple_GET_SIZE(code->co_names);
        Py_ssize_t n = exact_sequence_size(args[0]);
        int wait = 0;
        if (code->co_argcount == 2 && names == 3 && n >= 0 && PyLong_CheckExact(args[1])
            && !PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(code->co_names, 0), "range")
            && !PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(code->co_names, 1), "len")) {
            int overflow;
            long long width = PyLong_AsLongLongAndOverflow(args[1], &overflow);
            wait = n < 512 || overflow || width <= 1 || width > n;
        } else if (code->co_argcount == 3 && args[2] && PyLong_CheckExact(args[2])
                   && n >= 0 && names == 1 && epona_code_has_sum_name(code)) {
            Py_ssize_t m = exact_sequence_size(args[1]);
            wait = m >= 0 && (!m || n <= 8191 / m);
        } else if (code->co_argcount == 2 && Py_TYPE(args[0]) == Py_TYPE(args[1])
                   && (PyBytes_CheckExact(args[0]) || PyByteArray_CheckExact(args[0])
                       || PyUnicode_CheckExact(args[0]))) {
            n = PyObject_Length(args[0]);
            Py_ssize_t m = PyObject_Length(args[1]);
            if (names == 2 && epona_code_has_sum_name(code)
                && !PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(code->co_names, 1), "zip"))
                wait = n < 512 || m < 512;
            else if (names == 5 &&
                     !PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(code->co_names, 0), "len"))
                wait = !m || n <= 8191 / m;
        }
        if (wait) {
            meta->flags |= META_FLAG_SMALL_BATCH;
            return MATH_WAIT;
        }
    }
#endif
    if (json_candidate(code)) {
        if (json_profitable(args,code->co_argcount)) return MATH_NOW;
        meta->flags |= META_FLAG_SMALL_BATCH;
        return MATH_WAIT;
    }
    if (!code->co_argcount || PyLong_CheckExact(args[0])) {
        /* A size hint only. Exact range bounds are verified in the plan. */
        Py_ssize_t names = PyTuple_GET_SIZE(code->co_names);
        if (!names || names > 2 || Py_SIZE(code) > 128 ||
            (names == 2 && !epona_code_has_sum_name(code)) ||
            PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(code->co_names, names-1), "range"))
            return MATH_NORMAL;
        int large = 0;
        for (int i = 0; i < code->co_argcount; i++) {
            if (!args[i] || !PyLong_CheckExact(args[i])) return MATH_NORMAL;
            int overflow;
            long long v = PyLong_AsLongLongAndOverflow(args[i], &overflow);
            if (overflow) return MATH_NORMAL;
            if (v >= 8192 || v <= -8192) large = 1;
        }
        Py_ssize_t constants = PyTuple_GET_SIZE(code->co_consts);
        if (constants > 16) return MATH_NORMAL;
        for (Py_ssize_t i = 0; !large && i < constants; i++) {
            PyObject *c = PyTuple_GET_ITEM(code->co_consts, i);
            if (!PyLong_CheckExact(c)) continue;
            int overflow;
            long long v = PyLong_AsLongLongAndOverflow(c, &overflow);
            if (!overflow && (v >= 8192 || v <= -8192)) large = 1;
        }
        return large ? MATH_NOW : MATH_NORMAL;
    }
    if (!record_candidate(code) &&
        (code->co_argcount == 1 ||
         (code->co_argcount == 2 && args[1] &&
          (exact_sequence_size(args[0]) < 0 || exact_sequence_size(args[1]) < 0))) &&
        (meta->flags & META_FLAG_HAS_LOOP) && epona_sum_generator(code)) {
        Py_ssize_t n = code->co_argcount == 1 ? single_size(args[0])
                       : (exact_sequence_size(args[0]) < 0 ? single_size(args[1]) : single_size(args[0]));
        if (n < 0) return MATH_NORMAL;
        if (n >= 512 && n <= 262144) return MATH_NOW;
        if (g_experimental_semantics && meta->call_count >= g_loop_threshold && n >= 32 && n <= 262144) return MATH_NORMAL;
        meta->flags |= META_FLAG_SMALL_BATCH;
        return MATH_WAIT;
    }
    if (code->co_argcount == 1 && (meta->flags & META_FLAG_HAS_LOOP) &&
        exact_sequence_size(args[0]) >= 128 && epona_two_iterators(code)) return MATH_NOW;
    if (code->co_argcount == 3 && args[1] && args[2] && PyLong_CheckExact(args[2]) &&
        epona_two_iterators(code)) {
        Py_ssize_t n = exact_sequence_size(args[0]), m = exact_sequence_size(args[1]);
        if (n >= 0 && m >= 0 && n <= 262144 && m <= 262144) {
            if (n * m >= 4096) return MATH_NOW;
            meta->flags |= META_FLAG_SMALL_BATCH;
            return MATH_WAIT;
        }
    }
    if (meta->call_count == 1 && (meta->flags & META_FLAG_HAS_LOOP) &&
        epona_scan_relational_candidate(code)) {
        if (code->co_argcount == 1 && exact_sequence_size(args[0]) >= 256) return MATH_NOW;
        if (code->co_argcount == 2 && args[1] &&
            exact_sequence_size(args[0]) >= 64 && exact_sequence_size(args[1]) >= 64) return MATH_NOW;
    }
    if (code->co_argcount == 3 && args[1] && args[2] && epona_sum_generator(code)) {
        Py_ssize_t n = exact_sequence_size(args[0]), w = exact_sequence_size(args[1]);
        Py_ssize_t m = exact_sequence_size(args[2]);
        if (n > w) n = w;
        if (n < 0 || m < 0 || n > 262144 || m > 262144 - n) return MATH_NORMAL;
        if (n * m >= 8192) return MATH_NOW;
        meta->flags |= META_FLAG_SMALL_BATCH;
        return MATH_WAIT;
    }
    if (!(meta->flags & META_FLAG_HAS_LOOP) || code->co_argcount != 2 || !args[1])
        return MATH_NORMAL;
    int waiting = meta->flags & META_FLAG_SMALL_BATCH;
    meta->flags &= ~META_FLAG_SMALL_BATCH;
    Py_ssize_t n = exact_sequence_size(args[0]), m = exact_sequence_size(args[1]);
    if (n < 0 || m < 0) return MATH_NORMAL;
    if (convolve_packed_candidate(code)) {
        if (n >= 16 && m >= 16 && n <= 262144 && m <= 262144) return MATH_NOW;
        return MATH_NORMAL;
    }
    if (g_set_algebra && n && PyAnySet_CheckExact(set_row_at(args[0], PyList_CheckExact(args[0]), 0))) {
        if (m >= 16 && m <= SET_MEMBER_LIMIT && n <= SET_MEMBER_LIMIT)
            return m >= 128 ? MATH_NOW : MATH_NORMAL;
    } else {
        if (!waiting && !epona_two_iterators(code) && !epona_sum_generator(code)) return MATH_NORMAL;
        /* Even the cheapest factored plan must pay for input and output.
         * Try both domain orders before the complete matcher resolves them. */
        double cost, stock;
        if ((aggregate_cost(args[0], args[1], AG_PRODUCT, &cost, &stock) && cost < 0.65 * stock) ||
            (aggregate_cost(args[1], args[0], AG_PRODUCT, &cost, &stock) && cost < 0.65 * stock))
            return n * m >= 8192 ? MATH_NOW : MATH_NORMAL;
    }
    meta->flags |= META_FLAG_SMALL_BATCH;
    return MATH_WAIT;
}

static int batch_profitable(int guard, PyObject *const *args) {
    if (guard == -6 || guard == -7) return json_profitable(args, guard == -6 ? 1 : 2);
    if (guard <= -3) {
        int col = guard == -4;
        Py_ssize_t n = args[col] ? (guard == -5 ? exact_sequence_size(args[col]) : single_size(args[col])) : -1;
        if (guard == -5) {
            Py_ssize_t m = args[1] ? exact_sequence_size(args[1]) : -1;
            if (m < n) n = m;
        }
        return n >= 512 && n <= 262144;
    }
    if (guard == -2) {
        Py_ssize_t n = args[0] ? exact_sequence_size(args[0]) : -1;
        return n >= 128 && n <= 131072;
    }
    if (!args[0] || !args[1]) return 0;
    if (guard >= 64) {
        if (!args[2]) return 0;
        Py_ssize_t n = exact_sequence_size(args[0]), w = exact_sequence_size(args[1]);
        double cost, stock;
        return aggregate_cost(args[n > w], args[2], guard - 64, &cost, &stock) &&
               cost < 0.65 * stock;
    }
    if (guard < 0) {
        Py_ssize_t n = exact_sequence_size(args[0]), m = exact_sequence_size(args[1]);
        return n > 0 && n <= SET_MEMBER_LIMIT && m >= 16 && m <= SET_MEMBER_LIMIT;
    }
    int inner = (guard - 1) & 1;
    double cost, stock;
    return aggregate_cost(args[inner], args[1-inner], (guard - 1) / 2, &cost, &stock) &&
           cost < 0.65 * stock;
}

/* O(1) representation-aware argument matcher (zero sequence scan!). */
static inline ZaGuardStatus pic_entry_match(
    const PicEntry *ent,
    PyObject *const *locals,
    int stacktop
) {
    int nargs = ent->nargs;
    if (EPONA_UNLIKELY(nargs > 8 || stacktop < nargs)) {
        return ZA_STATUS_FRAME_INELIGIBLE;
    }
    if (ent->batch_guard && !batch_profitable(ent->batch_guard, locals))
        return ZA_STATUS_VALUE_DEOPT;
    if (ent->check_arg_types) {
        int check_ek = ent->check_elem_kinds;
        for (int a = 0; a < nargs; a++) {
            PyObject *lv = locals[a];
            PyObject *gt = ent->guard_types[a];
            if (EPONA_UNLIKELY(lv == NULL || (gt != NULL && (PyObject *)Py_TYPE(lv) != gt))) {
                return ZA_STATUS_TYPE_MISMATCH;
            }
            if (EPONA_UNLIKELY(check_ek && ent->elem_kinds[a] != ELEM_KIND_ANY)) {
                uint8_t ek = ent->elem_kinds[a];
                if (ek >= ELEM_KIND_TUP2_I64_LIST_I64) {
                    if (EPONA_UNLIKELY(gt != (PyObject *)&PyTuple_Type || PyTuple_GET_SIZE(lv) != 2)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    PyObject *e0 = PyTuple_GET_ITEM(lv, 0);
                    PyObject *e1 = PyTuple_GET_ITEM(lv, 1);
                    if (EPONA_UNLIKELY(Py_TYPE(e0) != &PyLong_Type)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    if (ek == ELEM_KIND_TUP2_I64_LIST_F64) {
                        if (EPONA_UNLIKELY(Py_TYPE(e1) != &PyList_Type || PyList_GET_SIZE(e1) == 0 ||
                                           Py_TYPE(PyList_GET_ITEM(e1, 0)) != &PyFloat_Type)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    } else if (ek == ELEM_KIND_TUP2_I64_LIST_I64) {
                        if (EPONA_UNLIKELY(Py_TYPE(e1) != &PyList_Type || PyList_GET_SIZE(e1) == 0 ||
                                           Py_TYPE(PyList_GET_ITEM(e1, 0)) != &PyLong_Type)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    } else if (ek == ELEM_KIND_TUP2_I64_TUPLE_F64) {
                        if (EPONA_UNLIKELY(Py_TYPE(e1) != &PyTuple_Type || PyTuple_GET_SIZE(e1) == 0 ||
                                           Py_TYPE(PyTuple_GET_ITEM(e1, 0)) != &PyFloat_Type)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    }
                    continue;
                }
                PyObject *e0 = NULL;
                if (gt == (PyObject *)&PyList_Type) {
                    if (EPONA_UNLIKELY(PyList_GET_SIZE(lv) == 0)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    e0 = PyList_GET_ITEM(lv, 0);
                } else if (gt == (PyObject *)&PyTuple_Type) {
                    if (EPONA_UNLIKELY(PyTuple_GET_SIZE(lv) == 0)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    e0 = PyTuple_GET_ITEM(lv, 0);
                }
                if (e0 != NULL) {
                    PyTypeObject *etp = Py_TYPE(e0);
                    if (ek == ELEM_KIND_INT) {
                        if (EPONA_UNLIKELY(etp != &PyLong_Type)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    } else if (ek == ELEM_KIND_FLOAT) {
                        if (EPONA_UNLIKELY(etp != &PyFloat_Type)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    }
                }
            }
        }
    } else {
        for (int a = 0; a < nargs; a++) {
            if (EPONA_UNLIKELY(locals[a] == NULL)) {
                return ZA_STATUS_TYPE_MISMATCH;
            }
        }
    }
    if (EPONA_UNLIKELY(ent->dep_count != 0 && !entry_deps_valid(ent))) {
        return ZA_STATUS_DEP_INVALID;
    }
    return ZA_STATUS_OK;
}

/* Outlined cold compile trigger helper */
static EPONA_COLD PyObject *za_trigger_compile(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    PyObject *callback = (meta->flags & META_FLAG_MATH_PROBE) ? g_math_callback : g_compile_callback;
    meta->flags &= ~META_FLAG_MATH_PROBE;
    uint8_t prev_state = meta->state;
    meta->state = STATE_COMPILING;
    mark_admission(code, ADMISSION_COMPILE);
    g_total_compile_triggers++;
    g_active_callbacks++;
    tls_in_hook_callback = 1;

    int nargs = code->co_argcount;
    PyObject *args_tup = PyTuple_New(nargs);
    if (args_tup) {
        for (int i = 0; i < nargs; i++) {
            PyObject *v = epona_frame_get_local_borrowed(frame, i);
            if (!v) v = Py_None;
            Py_INCREF(v);
            PyTuple_SET_ITEM(args_tup, i, v);
        }
        PyObject *funcobj = epona_frame_get_funcobj(frame);
        PyObject *cb_res = PyObject_CallFunctionObjArgs(
            callback,
            (PyObject *)code,
            args_tup,
            frame->f_globals ? frame->f_globals : Py_None,
            frame->f_builtins ? frame->f_builtins : Py_None,
            funcobj ? funcobj : Py_None,
            NULL
        );
        Py_XDECREF(cb_res);
        if (PyErr_Occurred()) PyErr_Clear();
        Py_DECREF(args_tup);
    }

    tls_in_hook_callback = 0;
    g_active_callbacks--;
    if (meta->state == STATE_COMPILING) {
        /* Callback deferred (e.g. revalidation race) without explicit attach/reject/blacklist. */
        meta->retries++;
        if (meta->spec && meta->spec->pic_count > 0) {
            meta->state = STATE_SPECIALIZED;
        } else if (meta->retries >= 8) {
            meta->state = STATE_BLACKLISTED;
        } else {
            meta->state = (prev_state == STATE_SPECIALIZED) ? STATE_COLD : prev_state;
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (meta->state == STATE_SPECIALIZED) {
        return za_eval_frame(tstate, frame, throwflag);
    }
    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
}

/* Outlined cold path for uninitialized, cold, profile-only, or stale-generation code */
static EPONA_COLD PyObject *za_eval_cold(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    if (meta == NULL || meta->generation != g_runtime_generation) mark_admission(code, ADMISSION_SCREENED);
    if (meta == NULL) {
        int has_loop = 0;
        if (!g_profile_only && !screen_code(code, &has_loop)) {
            mark_admission(code, ADMISSION_STATIC);
            if (epona_code_set_extra((PyObject *)code, g_extra_idx, &g_ineligible_sentinel) < 0) {
                PyErr_Clear();
            }
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
        if (g_profile_only && (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS) || code->co_argcount > 8 || code->co_kwonlyargcount != 0)) {
            if (epona_code_set_extra((PyObject *)code, g_extra_idx, &g_ineligible_sentinel) < 0) {
                PyErr_Clear();
            }
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
        meta = (CodeMeta *)calloc(1, sizeof(CodeMeta));
        if (!meta) {
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
        meta->generation = g_runtime_generation;
        meta->state = STATE_COLD;
        if (!g_profile_only) {
            meta->flags = META_FLAG_LOOP_CHECKED | (has_loop ? META_FLAG_HAS_LOOP : 0);
        }
        if (epona_code_set_extra((PyObject *)code, g_extra_idx, meta) < 0) {
            PyErr_Clear();
            free(meta);
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    } else if (meta->generation != g_runtime_generation) {
        reset_code_meta(meta);
    }

    /* A disabled experimental region cannot be handled by the generic
     * aggregate matcher (which accepts only non-JSON reductions).
     * Keep this rejection generation-local: a later install may enable
     * fusion for the very same code. Never write the static sentinel here.
     * Do not affect profile-only operation or explicit attached entries. */
    if (!g_profile_only && !json_regions && meta->state == STATE_COLD &&
        meta->call_count == 0 && json_region_shape(code)) {
        meta->state = STATE_BLACKLISTED;
    }
    if (meta->state == STATE_BLACKLISTED) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }
    if (meta->call_count != UINT32_MAX) meta->call_count++;

    if (g_profile_only) {
        if (g_profile_callback != NULL && (meta->call_count == 1 || meta->call_count == g_hot_threshold)) {
            g_active_callbacks++;
            tls_in_hook_callback = 1;
            int nargs = code->co_argcount;
            PyObject *arg_types = PyTuple_New(nargs);
            if (arg_types) {
                for (int i = 0; i < nargs; i++) {
                    PyObject *v = epona_frame_get_local_borrowed(frame, i);
                    PyObject *t = v ? (PyObject *)Py_TYPE(v) : Py_None;
                    Py_INCREF(t);
                    PyTuple_SET_ITEM(arg_types, i, t);
                }
                PyObject *cb_res = PyObject_CallFunctionObjArgs(
                    g_profile_callback, (PyObject *)code, arg_types, frame->f_globals, NULL
                );
                Py_XDECREF(cb_res);
                if (PyErr_Occurred()) PyErr_Clear();
                Py_DECREF(arg_types);
            }
            tls_in_hook_callback = 0;
            g_active_callbacks--;
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    if (meta->state == STATE_COLD && g_compile_callback != NULL) {
        if (meta->call_count == 1) {
            int nargs = code->co_argcount;
            PyObject *args_buf[8];
            PyObject *const *locals = NULL;
            if (nargs >= 1 && nargs <= 8 &&
                epona_frame_stacktop(frame) >= nargs &&
                epona_frame_extract_args(frame, nargs, args_buf, &locals) &&
                za_try_fast_match_attach(code, meta, locals, nargs, frame->f_globals, frame->f_builtins)) {
                return za_eval_frame(tstate, frame, throwflag);
            }
        }
        if (meta->call_count == 1 || (meta->flags & META_FLAG_SMALL_BATCH)) {
            int nargs = code->co_argcount;
            PyObject *args_buf[8];
            PyObject *const *locals = NULL;
            if (nargs <= 8 && epona_frame_stacktop(frame) >= nargs &&
                epona_frame_extract_args(frame, nargs, args_buf, &locals)) {
                MathAdmission choice = math_admission(code, meta, locals);
                if (choice == MATH_WAIT) return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
                if (choice == MATH_NOW) {
                    meta->flags |= META_FLAG_MATH_PROBE;
                    return za_trigger_compile(tstate, frame, throwflag, code, meta);
                }
            }
        }
        if (meta->call_count >= g_loop_threshold && !(meta->flags & META_FLAG_LOOP_CHECKED)) {
            meta->flags |= META_FLAG_LOOP_CHECKED;
            if (epona_code_likely_has_loop(code)) {
                meta->flags |= META_FLAG_HAS_LOOP;
            }
        }
        uint32_t thresh = (meta->flags & META_FLAG_HAS_LOOP) ? g_loop_threshold : g_hot_threshold;
        if (meta->call_count >= thresh) {
            int nargs = code->co_argcount;
            PyObject *args_buf[8];
            PyObject *const *locals = NULL;
            if (epona_frame_stacktop(frame) >= nargs &&
                epona_frame_extract_args(frame, nargs, args_buf, &locals)) {
                if (meta->spec != NULL && meta->spec->rejected_sig_count > 0) {
                    uint64_t sh = compute_sig_hash(locals, nargs);
                    if (sig_is_rejected(meta->spec, sh)) {
                        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
                    }
                }
                if (!args_can_be_observed(code, locals, nargs)) {
                    mark_admission(code, ADMISSION_ARGUMENT_TYPES);
                    reject_sig_internal(meta, locals, nargs);
                    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
                }
            }
            return za_trigger_compile(tstate, frame, throwflag, code, meta);
        }
    }

    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
}

/* Outlined polymorphic dispatch, guard-fail fallback, hot-entry promotion, and recompile */
static EPONA_COLD PyObject *za_eval_poly_or_miss(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta,
    SpecState *spec,
    int start_idx,
    ZaGuardStatus mono_status,
    int env_valid
) {
    if (env_valid) {
        int stacktop = epona_frame_stacktop(frame);
        int code_nargs = code->co_argcount;
        PyObject *args_buf[8];
        PyObject *const *locals = NULL;
        int args_ok = (code_nargs <= 8 && stacktop >= code_nargs &&
                       epona_frame_extract_args(frame, code_nargs, args_buf, &locals));
        ZaGuardStatus best_status = args_ok ? mono_status : ZA_STATUS_FRAME_INELIGIBLE;
        int matched_exact_entry = (mono_status == ZA_STATUS_VALUE_DEOPT);

        if (args_ok) {
            for (int p = start_idx; p < spec->pic_count; p++) {
                PicEntry *ent = spec_pic_entry(spec, p);
                ZaGuardStatus st = pic_entry_match(ent, locals, stacktop);
                if (st != ZA_STATUS_OK) {
                    if (st == ZA_STATUS_REPR_MISMATCH || st == ZA_STATUS_DEP_INVALID) {
                        best_status = st;
                    }
                    continue;
                }
                matched_exact_entry = 1;

                int do_time = (g_telemetry_level == TELEMETRY_DETAILED) ||
                              (g_telemetry_level == TELEMETRY_SAMPLED && ((spec->hits & 63u) == 0));
                uint64_t t0 = do_time ? now_ns() : 0;
                PyObject *res = NULL;
                int guard_failed = 0;

                ZigNativeFn native_fn = ent->native_fn;
                ZaCtxNativeFn ctx_fn = ent->ctx_fn;
                const void *ctx_ptr = ent->ctx_ptr;
                PyObject *library = ((native_fn != NULL || ctx_fn != NULL) && ent->library != NULL)
                                    ? Py_NewRef(ent->library) : NULL;
                PyObject *callable = (native_fn == NULL && ctx_fn == NULL && ent->py_callable != NULL)
                                     ? Py_NewRef(ent->py_callable) : NULL;

                if (native_fn != NULL) {
                    res = native_fn(locals, ent->nargs, frame->f_globals, &guard_failed);
                    Py_XDECREF(library);
                } else if (ctx_fn != NULL) {
                    res = ctx_fn(ctx_ptr, locals, ent->nargs, frame->f_globals, &guard_failed);
                    Py_XDECREF(library);
                } else if (callable != NULL) {
                    res = PyObject_Vectorcall(callable, locals, (size_t)ent->nargs, NULL);
                    Py_DECREF(callable);
                    if (res != NULL && g_fallback_sentinel != NULL && res == g_fallback_sentinel) {
                        Py_DECREF(res);
                        res = NULL;
                        guard_failed = 1;
                    }
                } else {
                    guard_failed = 1;
                }

                if (!guard_failed) {
                    ent->entry_hits++;
                    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
                        spec->hits++;
                        g_total_native_hits++;
                        if (do_time) {
                            uint64_t dt = now_ns() - t0;
                            spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
                        }
                    }
                    /* Promote hot polymorphic entry into inline mono slot! */
                    if (p > 0 && ent->entry_hits > spec->mono.entry_hits) {
                        PicEntry tmp = spec->mono;
                        spec->mono = *ent;
                        *ent = tmp;
                        g_total_pic_promotions++;
                    }
                    epona_clear_and_pop_frame(tstate, frame);
                    return res;
                }
                if (PyErr_Occurred()) {
                    g_total_exceptions++;
                    epona_clear_and_pop_frame(tstate, frame);
                    return NULL;
                }
                best_status = ZA_STATUS_VALUE_DEOPT;
            }
        }

        spec->guard_fails++;
        g_total_guard_fails++;
        if (best_status == ZA_STATUS_TYPE_MISMATCH) g_total_type_mismatches++;
        else if (best_status == ZA_STATUS_REPR_MISMATCH) g_total_repr_mismatches++;
        else if (best_status == ZA_STATUS_VALUE_DEOPT) g_total_value_deopts++;
        else if (best_status == ZA_STATUS_DEP_INVALID) {
            mark_admission(code, ADMISSION_DEPENDENCY);
            g_total_dep_invalidations++;
        }
        else if (best_status == ZA_STATUS_FRAME_INELIGIBLE) g_total_frame_ineligible++;

        /* Trigger specialization for novel type OR representation mismatch unless already rejected! */
        if (args_ok && !matched_exact_entry &&
            (best_status == ZA_STATUS_TYPE_MISMATCH || best_status == ZA_STATUS_REPR_MISMATCH) &&
            spec->pic_count < MAX_PIC_ENTRIES &&
            g_compile_callback != NULL && !g_profile_only &&
            meta->retries < 16) {
            uint64_t sh = compute_sig_hash(locals, code_nargs);
            if (!sig_is_rejected(spec, sh)) {
                if (za_try_fast_match_attach(code, meta, locals, code_nargs, frame->f_globals, frame->f_builtins)) {
                    return za_eval_frame(tstate, frame, throwflag);
                }
                return za_trigger_compile(tstate, frame, throwflag, code, meta);
            }
        }
        return &g_fallback_marker;
    }

    spec->guard_fails++;
    g_total_guard_fails++;
    int fast_ok = epona_can_pop_frame_fast(tstate, frame);
    if (!fast_ok) {
        g_total_frame_ineligible++;
        return &g_fallback_marker;
    }
    if (!guards_valid(spec, frame)) {
        mark_admission(code, ADMISSION_DEPENDENCY);
        g_total_dep_invalidations++;
        if (g_compile_callback != NULL && !g_profile_only && spec->guard_fails <= 16) {
            for (int i = 0; i < spec->pic_count; i++) {
                clear_entry(spec_pic_entry(spec, i));
            }
            spec->pic_count = 0;
            spec->rejected_sig_count = 0;
            meta->state = STATE_COLD;
            meta->call_count = g_hot_threshold;
            return za_trigger_compile(tstate, frame, throwflag, code, meta);
        }
    }
    return &g_fallback_marker;
}

/* Dedicated monomorphic native dispatcher: keeps za_eval_frame razor-thin and
 * free of stack-canary / native-call register pressure on unsupported frames.
 * Returns &g_fallback_marker when execution must fall back to CPython, allowing
 * za_eval_frame to unwind this frame before tail-calling _PyEval_EvalFrameDefault. */
static EPONA_NOINLINE PyObject *za_dispatch_mono(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }
    if (EPONA_UNLIKELY(!epona_c_stack_has_headroom(tstate))) {
        return &g_fallback_marker;
    }

    SpecState *spec = meta->spec;
    if (EPONA_UNLIKELY(!epona_can_pop_frame_fast(tstate, frame) || !guards_valid(spec, frame))) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 0, ZA_STATUS_DEP_INVALID, 0);
    }

    PicEntry *ent = &spec->mono;
    int nargs = ent->nargs;
    int stacktop = epona_frame_stacktop(frame);
    PyObject *args_buf[8];
    PyObject *const *locals = NULL;
    if (EPONA_UNLIKELY(nargs > 8 || stacktop < nargs ||
                       !epona_frame_extract_args(frame, nargs, args_buf, &locals))) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, ZA_STATUS_FRAME_INELIGIBLE, 1);
    }

    ZaGuardStatus mstatus = pic_entry_match(ent, locals, stacktop);
    if (EPONA_UNLIKELY(mstatus != ZA_STATUS_OK)) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, mstatus, 1);
    }

    int do_time = (g_telemetry_level >= TELEMETRY_SAMPLED) &&
                  (g_telemetry_level == TELEMETRY_DETAILED || ((spec->hits & 63u) == 0));
    uint64_t t0 = EPONA_UNLIKELY(do_time) ? now_ns() : 0;
    PyObject *res = NULL;
    int guard_failed = 0;

    ZigNativeFn native_fn = ent->native_fn;
    ZaCtxNativeFn ctx_fn = ent->ctx_fn;
    if (EPONA_LIKELY(native_fn != NULL)) {
        PyObject *library = Py_XNewRef(ent->library);
        res = native_fn(locals, nargs, frame->f_globals, &guard_failed);
        Py_XDECREF(library);
    } else if (EPONA_LIKELY(ctx_fn != NULL)) {
        const void *ctx_ptr = ent->ctx_ptr;
        PyObject *library = Py_XNewRef(ent->library);
        res = ctx_fn(ctx_ptr, locals, nargs, frame->f_globals, &guard_failed);
        Py_XDECREF(library);
    } else if (ent->py_callable != NULL) {
        PyObject *callable = Py_NewRef(ent->py_callable);
        res = PyObject_Vectorcall(callable, locals, (size_t)nargs, NULL);
        Py_DECREF(callable);
        if (res != NULL && g_fallback_sentinel != NULL && res == g_fallback_sentinel) {
            Py_DECREF(res);
            res = NULL;
            guard_failed = 1;
        }
    } else {
        guard_failed = 1;
    }

    if (EPONA_LIKELY(!guard_failed)) {
        ent->entry_hits++;
        if (g_telemetry_level >= TELEMETRY_COUNTERS) {
            spec->hits++;
            g_total_native_hits++;
            if (EPONA_UNLIKELY(do_time)) {
                uint64_t dt = now_ns() - t0;
                spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
            }
        }
        epona_clear_and_pop_frame(tstate, frame);
        return res;
    }
    if (EPONA_UNLIKELY(PyErr_Occurred() != NULL)) {
        g_total_exceptions++;
        epona_clear_and_pop_frame(tstate, frame);
        return NULL;
    }
    return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, ZA_STATUS_VALUE_DEOPT, 1);
}

/* Razor-thin PEP 523 eval-frame gate: zero TLS PLT call, zero stack canary,
 * immediate tail-call to _PyEval_EvalFrameDefault on unsupported/blacklisted frames. */
static PyObject *za_eval_frame(PyThreadState *tstate, _PyInterpreterFrame *frame, int throwflag) {
    if (EPONA_UNLIKELY(
            !g_hook_enabled || throwflag || in_hook_callback() ||
            epona_tracing_active(tstate) ||
            tstate->interp != g_installed_interp)) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    PyCodeObject *code = epona_frame_get_code(frame);
    if (EPONA_UNLIKELY(code == NULL || epona_monitoring_active(tstate, code))) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    CodeMeta *meta = NULL;
    if (EPONA_LIKELY(code->co_extra != NULL)) {
        if (EPONA_UNLIKELY(epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&meta) < 0)) {
            PyErr_Clear();
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    }

    if (EPONA_UNLIKELY(meta == &g_ineligible_sentinel)) {
        mark_admission(code, ADMISSION_SCREENED | ADMISSION_STATIC);
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (EPONA_UNLIKELY(meta == NULL || meta->generation != g_runtime_generation)) {
        return za_eval_cold(tstate, frame, throwflag, code, meta);
    }
    if (meta->state == STATE_BLACKLISTED) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (EPONA_LIKELY(meta->state == STATE_SPECIALIZED)) {
        PyObject *res = za_dispatch_mono(tstate, frame, throwflag, code, meta);
        if (EPONA_LIKELY(res != &g_fallback_marker)) {
            return res;
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    return za_eval_cold(tstate, frame, throwflag, code, meta);
}

#if EPONA_HAS_FUNC_WATCHERS
/* =========================================================================
 * Selective Per-Function Vectorcall Interception (CPython 3.12+)
 * Keeps interp->eval_frame == NULL so ALL unsupported functions execute with
 * 100% stock CPython CALL_PY_EXACT_ARGS inlining and adaptive specialization!
 * ========================================================================= */

static PyObject *za_func_vectorcall(
    PyObject *func_obj,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
);

static inline size_t func_ptr_hash(PyFunctionObject *f) {
    uint64_t x = (uint64_t)(uintptr_t)f;
    x = (x >> 4) * 11400714819323198485ULL;
    return (size_t)(x ^ (x >> 32));
}

static int hooked_funcs_rehash(size_t new_cap) {
    PyFunctionObject **new_tbl = (PyFunctionObject **)calloc(new_cap, sizeof(PyFunctionObject *));
    if (!new_tbl) return -1;
    size_t mask = new_cap - 1;
    size_t count = 0;
    if (g_hooked_funcs) {
        for (size_t i = 0; i < g_hooked_cap; i++) {
            PyFunctionObject *f = g_hooked_funcs[i];
            if (f != NULL && f != FUNC_SLOT_TOMBSTONE) {
                size_t idx = func_ptr_hash(f) & mask;
                while (new_tbl[idx] != NULL) {
                    idx = (idx + 1) & mask;
                }
                new_tbl[idx] = f;
                count++;
            }
        }
        free(g_hooked_funcs);
    }
    g_hooked_funcs = new_tbl;
    g_hooked_cap = new_cap;
    g_hooked_count = count;
    g_hooked_used = count;
    return 0;
}

static int hooked_funcs_add(PyFunctionObject *func) {
    if (g_hooked_cap == 0 || (g_hooked_used + 1) * 10 >= g_hooked_cap * 6) {
        size_t next_cap = g_hooked_cap == 0 ? 128 : (g_hooked_count * 2 >= g_hooked_cap ? g_hooked_cap * 2 : g_hooked_cap);
        if (hooked_funcs_rehash(next_cap) < 0) return -1;
    }
    size_t mask = g_hooked_cap - 1;
    size_t idx = func_ptr_hash(func) & mask;
    size_t first_tomb = (size_t)-1;
    for (size_t probe = 0; probe < g_hooked_cap; probe++) {
        size_t pos = (idx + probe) & mask;
        PyFunctionObject *slot = g_hooked_funcs[pos];
        if (slot == func) return 0;
        if (slot == FUNC_SLOT_TOMBSTONE && first_tomb == (size_t)-1) {
            first_tomb = pos;
        }
        if (slot == NULL) {
            if (first_tomb != (size_t)-1) {
                g_hooked_funcs[first_tomb] = func;
            } else {
                g_hooked_funcs[pos] = func;
                g_hooked_used++;
            }
            g_hooked_count++;
            return 1;
        }
    }
    if (first_tomb != (size_t)-1) {
        g_hooked_funcs[first_tomb] = func;
        g_hooked_count++;
        return 1;
    }
    return -1;
}

static void hooked_funcs_remove(PyFunctionObject *func) {
    if (!g_hooked_funcs || g_hooked_cap == 0) return;
    size_t mask = g_hooked_cap - 1;
    size_t idx = func_ptr_hash(func) & mask;
    for (size_t probe = 0; probe < g_hooked_cap; probe++) {
        size_t pos = (idx + probe) & mask;
        PyFunctionObject *slot = g_hooked_funcs[pos];
        if (slot == NULL) return;
        if (slot == func) {
            g_hooked_funcs[pos] = FUNC_SLOT_TOMBSTONE;
            g_hooked_count--;
            return;
        }
    }
}

static void hook_function(PyFunctionObject *func) {
    if (func == NULL || func->vectorcall != g_default_func_vectorcall) {
        return;
    }
    if (hooked_funcs_add(func) < 0) {
        return;
    }
#if EPONA_PY_312
    /* CPython 3.12 MAKE_FUNCTION copies code->co_version into func->func_version
     * right after PyFunction_New fires PyFunction_EVENT_CREATE. Clearing co_version
     * prevents CALL_PY_EXACT_ARGS from bypassing our custom vectorcall. */
    if (func->func_code != NULL && PyCode_Check(func->func_code)) {
        ((PyCodeObject *)func->func_code)->co_version = 0;
    }
#endif
    PyFunction_SetVectorcall(func, za_func_vectorcall);
}

static void unhook_function(PyFunctionObject *func) {
    if (func == NULL) return;
    if (func->vectorcall == za_func_vectorcall) {
        PyFunction_SetVectorcall(func, g_default_func_vectorcall);
    }
    hooked_funcs_remove(func);
}

static void unhook_all_functions(void) {
    if (!g_hooked_funcs || g_hooked_cap == 0) return;
    for (size_t i = 0; i < g_hooked_cap; i++) {
        PyFunctionObject *f = g_hooked_funcs[i];
        if (f != NULL && f != FUNC_SLOT_TOMBSTONE) {
            if (f->vectorcall == za_func_vectorcall) {
                PyFunction_SetVectorcall(f, g_default_func_vectorcall);
            }
            g_hooked_funcs[i] = NULL;
        }
    }
    g_hooked_count = 0;
    g_hooked_used = 0;
}

static int epona_code_may_self_recurse(PyCodeObject *code) {
    if (code->co_names == NULL || !PyTuple_Check(code->co_names) || code->co_name == NULL) {
        return 0;
    }
    Py_ssize_t n = PyTuple_GET_SIZE(code->co_names);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *nm = PyTuple_GET_ITEM(code->co_names, i);
        if (nm == code->co_name ||
            (PyUnicode_Check(nm) && PyUnicode_Compare(nm, code->co_name) == 0)) {
            return 1;
        }
    }
    return 0;
}

static int screen_and_maybe_hook_function(PyFunctionObject *func, PyCodeObject *code) {
    if (func == NULL || code == NULL) {
        return 0;
    }
    if (func->vectorcall != g_default_func_vectorcall) {
        if (func->vectorcall != za_func_vectorcall) mark_admission(code, ADMISSION_VECTORCALL);
        return 0;
    }
    mark_admission(code, ADMISSION_SCREENED);
    if (is_excluded_module(func->func_module) || is_frozen_code(code)) {
        mark_admission(code, ADMISSION_EXCLUDED);
        return 0;
    }
    CodeMeta *meta = NULL;
    if (code->co_extra != NULL) {
        if (epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&meta) < 0) {
            PyErr_Clear();
            return 0;
        }
    }
    if (meta == &g_ineligible_sentinel) {
        if (!guarded_object_candidate(code) && !prefix_candidate(code) && !record_candidate(code) && !object_vm_candidate(code)) {
            mark_admission(code, ADMISSION_STATIC);
            return 0;
        }
        if (epona_code_set_extra((PyObject *)code, g_extra_idx, NULL) < 0) {
            PyErr_Clear();
            return 0;
        }
        meta = NULL;
    }
    if (meta != NULL && meta->generation == g_runtime_generation && meta->state == STATE_BLACKLISTED) {
        return 0;
    }
    int has_loop = 0;
    if (meta == NULL) {
        if (!screen_code(code, &has_loop)) {
            mark_admission(code, ADMISSION_STATIC);
            if (epona_code_set_extra((PyObject *)code, g_extra_idx, &g_ineligible_sentinel) < 0) {
                PyErr_Clear();
            }
            return 0;
        }
    } else if (meta->flags & META_FLAG_LOOP_CHECKED) {
        has_loop = (meta->flags & META_FLAG_HAS_LOOP) != 0;
    } else {
        has_loop = epona_code_likely_has_loop(code);
    }
    if (g_compiler_free && !has_loop && !epona_code_has_sum_name(code) &&
        !epona_code_may_self_recurse(code) && !guarded_object_candidate(code) &&
        !prefix_candidate(code) && !object_vm_candidate(code)) {
        mark_admission(code, ADMISSION_COMPILER_FREE);
        return 0;
    }
    hook_function(func);
    mark_admission(code, ADMISSION_HOOKED);
    return 1;
}

static int func_watch_callback(PyFunction_WatchEvent event, PyFunctionObject *func, PyObject *new_value) {
    if (event == PyFunction_EVENT_DESTROY) {
        hooked_funcs_remove(func);
        return 0;
    }
    if (!g_vc_mode || !g_hook_enabled) {
        return 0;
    }
    if (event == PyFunction_EVENT_CREATE) {
        PyObject *code_obj = PyFunction_GET_CODE((PyObject *)func);
        if (code_obj != NULL && PyCode_Check(code_obj)) {
            PyCodeObject *c = (PyCodeObject *)code_obj;
            if (!g_admission_diagnostics) {
                if ((c->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                                    CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS)) ||
                    c->co_argcount > 8 || c->co_kwonlyargcount != 0) {
                    return 0;
                }
                if (c->co_name && PyUnicode_Check(c->co_name) && PyUnicode_GET_LENGTH(c->co_name) > 0 &&
                    PyUnicode_READ_CHAR(c->co_name, 0) == '<') {
                    return 0;
                }
            }
            screen_and_maybe_hook_function(func, c);
        }
        return 0;
    }
    if (event == PyFunction_EVENT_MODIFY_CODE) {
        if (new_value != NULL && PyCode_Check(new_value)) {
            PyCodeObject *new_code = (PyCodeObject *)new_value;
            int has_loop = 0;
            unsigned int decision = ADMISSION_HOOKED;
            if (is_excluded_module(func->func_module)) decision = ADMISSION_EXCLUDED;
            else if (!screen_code(new_code, &has_loop)) decision = ADMISSION_STATIC;
            else if (g_compiler_free && !has_loop && !epona_code_has_sum_name(new_code) &&
                     !epona_code_may_self_recurse(new_code) &&
                     !guarded_object_candidate(new_code) && !prefix_candidate(new_code) &&
                     !object_vm_candidate(new_code)) decision = ADMISSION_COMPILER_FREE;
            if (decision == ADMISSION_HOOKED) {
                if (func->vectorcall == g_default_func_vectorcall) {
                    hook_function(func);
                }
                if (func->vectorcall != za_func_vectorcall) decision = ADMISSION_VECTORCALL;
            } else {
                unhook_function(func);
            }
            mark_admission(new_code, ADMISSION_SCREENED | decision);
        } else {
            unhook_function(func);
        }
        return 0;
    }
    return 0;
}

static void scan_existing_functions(PyCodeObject *only_code) {
#if EPONA_PY_312
    PyInterpreterState *interp = PyInterpreterState_Get();
    struct _gc_runtime_state *gc = &interp->gc;
    PyGC_Head *heads[NUM_GENERATIONS + 1];
    for (int g = 0; g < NUM_GENERATIONS; g++) {
        heads[g] = &gc->generations[g].head;
    }
    heads[NUM_GENERATIONS] = &gc->permanent_generation.head;
    for (int g = 0; g <= NUM_GENERATIONS; g++) {
        PyGC_Head *head = heads[g];
        for (PyGC_Head *node = _PyGCHead_NEXT(head); node != head; node = _PyGCHead_NEXT(node)) {
            PyObject *o = (PyObject *)(node + 1);
            if (Py_TYPE(o) != &PyFunction_Type) continue;
            PyFunctionObject *f = (PyFunctionObject *)o;
            PyObject *co = f->func_code;
            if (co == NULL || !PyCode_Check(co)) continue;
            if (only_code != NULL) {
                if ((PyCodeObject *)co == only_code) {
                    hook_function(f);
                }
            } else {
                screen_and_maybe_hook_function(f, (PyCodeObject *)co);
            }
        }
    }
    return;
#else
    if (g_gc_get_objects == NULL) {
        PyObject *gc_mod = PyImport_ImportModule("gc");
        if (!gc_mod) {
            PyErr_Clear();
            return;
        }
        g_gc_get_objects = PyObject_GetAttrString(gc_mod, "get_objects");
        Py_DECREF(gc_mod);
        if (!g_gc_get_objects) {
            PyErr_Clear();
            return;
        }
    }
    g_active_callbacks++;
    tls_in_hook_callback = 1;
    PyObject *objs = PyObject_CallNoArgs(g_gc_get_objects);
    tls_in_hook_callback = 0;
    g_active_callbacks--;
    if (!objs) {
        PyErr_Clear();
        return;
    }
    if (PyList_Check(objs)) {
        Py_ssize_t n = PyList_GET_SIZE(objs);
        for (Py_ssize_t i = 0; i < n; i++) {
            PyObject *o = PyList_GET_ITEM(objs, i);
            if (Py_TYPE(o) != &PyFunction_Type) continue;
            PyFunctionObject *f = (PyFunctionObject *)o;
            PyObject *co = f->func_code;
            if (co == NULL || !PyCode_Check(co)) continue;
            if (only_code != NULL) {
                if ((PyCodeObject *)co == only_code) {
                    hook_function(f);
                }
            } else {
                screen_and_maybe_hook_function(f, (PyCodeObject *)co);
            }
        }
    }
    Py_DECREF(objs);
#endif
}

static EPONA_COLD PyObject *za_trigger_compile_vc(
    PyFunctionObject *func,
    PyCodeObject *code,
    CodeMeta *meta,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
) {
    PyObject *callback = (meta->flags & META_FLAG_MATH_PROBE) ? g_math_callback : g_compile_callback;
    meta->flags &= ~META_FLAG_MATH_PROBE;
    uint8_t prev_state = meta->state;
    meta->state = STATE_COMPILING;
    mark_admission(code, ADMISSION_COMPILE);
    meta->flags |= META_FLAG_VC_HOOKED;
    g_total_compile_triggers++;
    g_active_callbacks++;
    tls_in_hook_callback = 1;

    int nargs = code->co_argcount;
    PyObject *args_tup = PyTuple_New(nargs);
    if (args_tup) {
        for (int i = 0; i < nargs; i++) {
            PyObject *v = args[i] ? args[i] : Py_None;
            Py_INCREF(v);
            PyTuple_SET_ITEM(args_tup, i, v);
        }
        PyObject *cb_res = PyObject_CallFunctionObjArgs(
            callback,
            (PyObject *)code,
            args_tup,
            func->func_globals ? func->func_globals : Py_None,
            func->func_builtins ? func->func_builtins : Py_None,
            (PyObject *)func,
            NULL
        );
        Py_XDECREF(cb_res);
        if (PyErr_Occurred()) PyErr_Clear();
        Py_DECREF(args_tup);
    }

    tls_in_hook_callback = 0;
    g_active_callbacks--;
    if (meta->state == STATE_COMPILING) {
        meta->retries++;
        if (meta->spec && meta->spec->pic_count > 0) {
            meta->state = STATE_SPECIALIZED;
        } else if (meta->retries >= 8) {
            meta->state = STATE_BLACKLISTED;
            unhook_function(func);
        } else {
            meta->state = (prev_state == STATE_SPECIALIZED) ? STATE_COLD : prev_state;
        }
        return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
    }
    if (meta->state == STATE_BLACKLISTED) {
        unhook_function(func);
        return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
    }
    if (meta->state == STATE_SPECIALIZED) {
        return za_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
    }
    return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
}

static EPONA_COLD PyObject *za_eval_cold_vc(
    PyFunctionObject *func,
    PyCodeObject *code,
    CodeMeta *meta,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
) {
    if (meta == NULL) {
        int has_loop = 0;
        if (!screen_code(code, &has_loop)) {
            mark_admission(code, ADMISSION_STATIC);
            if (epona_code_set_extra((PyObject *)code, g_extra_idx, &g_ineligible_sentinel) < 0) {
                PyErr_Clear();
            }
            unhook_function(func);
            return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
        }
        meta = (CodeMeta *)calloc(1, sizeof(CodeMeta));
        if (!meta) {
            return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
        }
        meta->generation = g_runtime_generation;
        meta->state = STATE_COLD;
        meta->flags = META_FLAG_LOOP_CHECKED | META_FLAG_VC_HOOKED | (has_loop ? META_FLAG_HAS_LOOP : 0);
        if (epona_code_set_extra((PyObject *)code, g_extra_idx, meta) < 0) {
            PyErr_Clear();
            free(meta);
            return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
        }
    } else if (meta == &g_ineligible_sentinel) {
        unhook_function(func);
        return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
    } else if (meta->generation != g_runtime_generation) {
        reset_code_meta(meta);
        meta->flags |= META_FLAG_VC_HOOKED;
    }

    /* Match the frame cold path; unhook without a Python compile callback.
     * The next install can reconsider the code with fusion enabled. */
    if (!g_profile_only && !json_regions && meta->state == STATE_COLD &&
        meta->call_count == 0 && json_region_shape(code)) {
        meta->state = STATE_BLACKLISTED;
    }
    if (meta->state == STATE_BLACKLISTED) {
        unhook_function(func);
        return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
    }

    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }
    if (meta->call_count != UINT32_MAX) meta->call_count++;

    if (meta->state == STATE_COLD && g_compile_callback != NULL) {
        if (record_candidate(code)) {
            Py_ssize_t seq_sz = exact_sequence_size(args[0]);
            if (seq_sz >= 0 ? seq_sz < 128 : !object_vm_candidate(code))
                return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
        }
        if (meta->call_count == 1) {
            if (prefix_candidate(code)) meta->flags |= META_FLAG_PREFIX;
            else meta->flags &= ~META_FLAG_PREFIX;
            int nargs = code->co_argcount;
            if (nargs >= 1 && nargs <= 8 &&
                za_try_fast_match_attach(code, meta, args, nargs, func->func_globals, func->func_builtins)) {
                return za_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
            }
        }
        if (meta->call_count == 1 || (meta->flags & META_FLAG_SMALL_BATCH)) {
            MathAdmission choice = math_admission(code, meta, args);
            if (choice == MATH_WAIT)
                return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
            if (choice == MATH_NOW) {
                meta->flags |= META_FLAG_MATH_PROBE;
                return za_trigger_compile_vc(func, code, meta, args, nargsf, kwnames);
            }
        }
        if (meta->call_count >= g_loop_threshold && !(meta->flags & META_FLAG_LOOP_CHECKED)) {
            meta->flags |= META_FLAG_LOOP_CHECKED;
            if (epona_code_likely_has_loop(code) || record_candidate(code)) {
                meta->flags |= META_FLAG_HAS_LOOP;
            }
        }
        uint32_t thresh = (meta->flags & META_FLAG_HAS_LOOP) ? g_loop_threshold : g_hot_threshold;
        if ((meta->flags & META_FLAG_PREFIX) && thresh < PREFIX_HOT_CALLS) thresh = PREFIX_HOT_CALLS;
        if (meta->call_count >= thresh) {
            int nargs = code->co_argcount;
            if (meta->spec != NULL && meta->spec->rejected_sig_count > 0) {
                uint64_t sh = compute_sig_hash(args, nargs);
                if (sig_is_rejected(meta->spec, sh)) {
                    if (meta->spec->pic_count == 0 && ++meta->spec->rej_sig_hits >= 64) {
                        meta->state = STATE_BLACKLISTED;
                        if (epona_scan_relational_candidate(code)) {
                            meta->flags |= META_FLAG_DEOPT_WAIT;
                        } else {
                            unhook_function(func);
                        }
                    }
                    return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
                }
            }
            if (g_hot_threshold >= 16 && nargs >= 1 && args[0] &&
                epona_scan_relational_candidate(code)) {
                Py_ssize_t sz0 = exact_sequence_size(args[0]);
                if (sz0 >= 0 && sz0 < 32) {
                    /* Size is a property of the call, not the code. */
                    meta->flags |= META_FLAG_TINY_SCAN;
                    return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
                }
            }
            if (!args_can_be_observed(code, args, nargs)) {
                mark_admission(code, ADMISSION_ARGUMENT_TYPES);
                reject_sig_internal(meta, args, nargs);
                if (meta->state == STATE_BLACKLISTED) {
                    unhook_function(func);
                }
                return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
            }
            return za_trigger_compile_vc(func, code, meta, args, nargsf, kwnames);
        }
    }
    return g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
}

static EPONA_COLD PyObject *za_eval_poly_or_miss_vc(
    PyFunctionObject *func,
    PyCodeObject *code,
    CodeMeta *meta,
    SpecState *spec,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames,
    int start_idx,
    ZaGuardStatus mono_status,
    int env_valid
) {
    int code_nargs = code->co_argcount;
    if (env_valid) {
        ZaGuardStatus best_status = mono_status;
        int matched_exact_entry = (mono_status == ZA_STATUS_VALUE_DEOPT);

        for (int p = start_idx; p < spec->pic_count; p++) {
            PicEntry *ent = spec_pic_entry(spec, p);
            ZaGuardStatus st = pic_entry_match(ent, args, code_nargs);
            if (st != ZA_STATUS_OK) {
                if (st == ZA_STATUS_REPR_MISMATCH || st == ZA_STATUS_DEP_INVALID) {
                    best_status = st;
                }
                continue;
            }
            matched_exact_entry = 1;

            int do_time = (g_telemetry_level == TELEMETRY_DETAILED) ||
                          (g_telemetry_level == TELEMETRY_SAMPLED && ((spec->hits & 63u) == 0));
            uint64_t t0 = do_time ? now_ns() : 0;
            PyObject *res = NULL;
            int guard_failed = 0;

            ZigNativeFn native_fn = ent->native_fn;
            ZaCtxNativeFn ctx_fn = ent->ctx_fn;
            const void *ctx_ptr = ent->ctx_ptr;
            PyObject *library = ((native_fn != NULL || ctx_fn != NULL) && ent->library != NULL)
                                ? Py_NewRef(ent->library) : NULL;
            PyObject *callable = (native_fn == NULL && ctx_fn == NULL && ent->py_callable != NULL)
                                 ? Py_NewRef(ent->py_callable) : NULL;

            if (native_fn != NULL) {
                res = native_fn(args, ent->nargs, func->func_globals, &guard_failed);
                Py_XDECREF(library);
            } else if (ctx_fn != NULL) {
                res = ctx_fn(ctx_ptr, args, ent->nargs, func->func_globals, &guard_failed);
                Py_XDECREF(library);
            } else if (callable != NULL) {
                res = PyObject_Vectorcall(callable, args, (size_t)ent->nargs, NULL);
                Py_DECREF(callable);
                if (res != NULL && g_fallback_sentinel != NULL && res == g_fallback_sentinel) {
                    Py_DECREF(res);
                    res = NULL;
                    guard_failed = 1;
                }
            } else {
                guard_failed = 1;
            }

            if (!guard_failed) {
                ent->entry_hits++;
                if (g_telemetry_level >= TELEMETRY_COUNTERS) {
                    spec->hits++;
                    g_total_native_hits++;
                    if (do_time) {
                        uint64_t dt = now_ns() - t0;
                        spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
                    }
                }
                if (p > 0 && ent->entry_hits > spec->mono.entry_hits) {
                    PicEntry tmp = spec->mono;
                    spec->mono = *ent;
                    *ent = tmp;
                    g_total_pic_promotions++;
                }
                return res;
            }
            if (PyErr_Occurred()) {
                g_total_exceptions++;
                return NULL;
            }
            best_status = ZA_STATUS_VALUE_DEOPT;
        }

        spec->guard_fails++;
        g_total_guard_fails++;
        if (best_status == ZA_STATUS_TYPE_MISMATCH) g_total_type_mismatches++;
        else if (best_status == ZA_STATUS_REPR_MISMATCH) g_total_repr_mismatches++;
        else if (best_status == ZA_STATUS_VALUE_DEOPT) {
            g_total_value_deopts++;
            if (spec->hits == 0 && spec->guard_fails >= 16) {
                /* Preserve the installed entry and its dependency guards.
                 * Recheck one call per 64 until the value domain changes. */
                meta->state = STATE_BLACKLISTED;
                meta->flags |= META_FLAG_DEOPT_WAIT;
                spec->rej_sig_hits = 64;
            }
        }
        else if (best_status == ZA_STATUS_DEP_INVALID) {
            mark_admission(code, ADMISSION_DEPENDENCY);
            g_total_dep_invalidations++;
        }
        else if (best_status == ZA_STATUS_FRAME_INELIGIBLE) g_total_frame_ineligible++;

        if (!matched_exact_entry &&
            (best_status == ZA_STATUS_TYPE_MISMATCH || best_status == ZA_STATUS_REPR_MISMATCH) &&
            spec->pic_count < MAX_PIC_ENTRIES &&
            g_compile_callback != NULL && !g_profile_only &&
            meta->retries < 16) {
            uint64_t sh = compute_sig_hash(args, code_nargs);
            if (!sig_is_rejected(spec, sh)) {
                if (!args_can_be_observed(code, args, code_nargs)) {
                    mark_admission(code, ADMISSION_ARGUMENT_TYPES);
                    reject_sig_internal(meta, args, code_nargs);
                    return &g_fallback_marker;
                }
                if (za_try_fast_match_attach(code, meta, args, code_nargs, func->func_globals, func->func_builtins)) {
                    return za_func_vectorcall((PyObject *)func, args, nargsf, kwnames);
                }
                return za_trigger_compile_vc(func, code, meta, args, nargsf, kwnames);
            }
        }
        return &g_fallback_marker;
    }

    spec->guard_fails++;
    g_total_guard_fails++;
    mark_admission(code, ADMISSION_DEPENDENCY);
    g_total_dep_invalidations++;
    if (g_compile_callback != NULL && !g_profile_only && spec->guard_fails <= 16) {
        for (int i = 0; i < spec->pic_count; i++) {
            clear_entry(spec_pic_entry(spec, i));
        }
        spec->pic_count = 0;
        spec->rejected_sig_count = 0;
        meta->state = STATE_COLD;
        meta->call_count = g_hot_threshold;
    if (!args_can_be_observed(code, args, code_nargs)) {
            mark_admission(code, ADMISSION_ARGUMENT_TYPES);
            reject_sig_internal(meta, args, code_nargs);
            return &g_fallback_marker;
        }
        return za_trigger_compile_vc(func, code, meta, args, nargsf, kwnames);
    }
    return &g_fallback_marker;
}

#if EPONA_PY_312
static uint64_t prefix_hits, prefix_rejects, prefix_deopts;
static uint64_t prefix_guard_ns, prefix_vm_ns, prefix_box_ns;

static PyObject *py_partial_stats(PyObject *self, PyObject *unused) {
    return Py_BuildValue("{s:K,s:K,s:K,s:K,s:K,s:K}",
        "transitions", (unsigned long long)prefix_hits,
        "early_rejects", (unsigned long long)prefix_rejects,
        "vm_deopts", (unsigned long long)prefix_deopts,
        "guard_ns", (unsigned long long)prefix_guard_ns,
        "vm_ns", (unsigned long long)prefix_vm_ns,
        "materialize_ns", (unsigned long long)prefix_box_ns);
}

/* No Python callback or tracked allocation between validation and commit.
 * Any fallible work happens before the thread owns a new frame. */
static PyObject *run_prefix(PyThreadState *ts, PyFunctionObject *func, PyCodeObject *code,
                            CodeMeta *meta, PyObject *const *args, int nargs) {
    SpecState *spec = meta->spec;
    PicEntry *entry = &spec->mono;
    const EponaPrefix *plan = entry->ctx_ptr;
    int timed = g_telemetry_level == TELEMETRY_DETAILED;
    uint64_t start = timed ? now_ns() : 0;
    uint64_t inputs[8], outputs[EPONA_PREFIX_OUTPUTS];
    PyObject *boxed[EPONA_PREFIX_OUTPUTS];
    if (!g_partial_execution || !_PyThreadState_HasStackSpace(ts, code->co_framesize) ||
        _PyInterpreterState_GetEvalFrameFunc(ts->interp) != _PyEval_EvalFrameDefault ||
        code->_co_instrumentation_version != ts->interp->monitoring_version ||
        _Py_atomic_load_relaxed(&ts->interp->ceval.eval_breaker) ||
        !guards_valid_func(spec, func)) {
        prefix_rejects++;
        goto miss;
    }
    if (pic_entry_match(entry, args, nargs) != ZA_STATUS_OK) goto reject;
    for (int i = 0; i < nargs; i++) {
        if (!PyFloat_CheckExact(args[i])) goto reject;
        double value = PyFloat_AS_DOUBLE(args[i]);
        if (!Py_IS_FINITE(value)) goto reject;
        memcpy(&inputs[i], &value, sizeof(value));
    }
    uint64_t ready = timed ? now_ns() : 0;
    if (!plan->run(plan->program, inputs, outputs)) {
        prefix_deopts++;
        g_total_value_deopts++;
        goto backoff;
    }
    uint64_t finished = timed ? now_ns() : 0;
    for (unsigned int i = 0; i < plan->outputs; i++) {
        double value;
        memcpy(&value, &outputs[i], sizeof(value));
        boxed[i] = PyFloat_FromDouble(value);
        if (!boxed[i]) {
            while (i) Py_DECREF(boxed[--i]);
            return NULL;
        }
    }

    /* _PyFrame_PushUnchecked consumes func and initializes the empty stack.
     * The evaluator assumes ownership of the frame and every slot. */
    Py_INCREF(func);
    _PyInterpreterFrame *frame = _PyFrame_PushUnchecked(ts, func, nargs + plan->outputs);
    for (int i = 0; i < nargs; i++) frame->localsplus[i] = Py_NewRef(args[i]);
    for (unsigned int i = 0; i < plan->outputs; i++) frame->localsplus[nargs+i] = boxed[i];
    frame->prev_instr = _PyCode_CODE(code) + plan->resume_byte / 2 - 1;
    entry->entry_hits++;
    meta->prefix_misses = 0;
    prefix_hits++;
    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        spec->hits++;
        g_total_native_hits++;
    }
    if (timed) {
        uint64_t end = now_ns();
        prefix_guard_ns += ready - start;
        prefix_vm_ns += finished - ready;
        prefix_box_ns += end - finished;
        spec->total_native_ns += end - start;
    }
    /* The suffix may raise, re-enter or uninstall Epona. Never touch the
     * PIC, interpret a result sentinel, or retry after this transfer. */
    return _PyEval_EvalFrameDefault(ts, frame, 0);

reject:
    prefix_rejects++;
backoff:
    /* Repeated value misses can cost more than the original program. Use
     * the existing 16-miss budget, reset on success. Temporary interpreter
     * conditions (monitoring, pending work, stack space) do not count. */
    if (++meta->prefix_misses >= 16) {
        unhook_function(func);
        meta->prefix_misses = 0;
    }
miss:
    spec->guard_fails++;
    g_total_guard_fails++;
    return &g_fallback_marker;
}
#endif

#if EPONA_PY_312
static OvmTrial *ovm_trial(ObjPlan *plan, PyObject *const *args, int nargs) {
    uint64_t sig = compute_sig_hash(args, nargs);
    for (int i = 0; i < nargs; i++) {
        PyObject *obj = args[i];
        Py_ssize_t n = exact_sequence_size(obj);
        if (n >= 0) {
            sig ^= (n < 32 ? 1u : n < 128 ? 2u : n < 4096 ? 3u : 4u);
            if (n && PyList_CheckExact(obj)) obj = PyList_GET_ITEM(obj, 0);
            else if (n && PyTuple_CheckExact(obj)) obj = PyTuple_GET_ITEM(obj, 0);
        }
        sig = (sig ^ (uintptr_t)Py_TYPE(obj) ^ Py_TYPE(obj)->tp_version_tag) * 1099511628211ULL;
    }
    if (!sig) sig = 1;
    for (int i = 0; i < MAX_PIC_ENTRIES; i++)
        if (plan->trials[i].signature == sig) return &plan->trials[i];
    OvmTrial *trial = &plan->trials[plan->next_trial];
    plan->next_trial = (plan->next_trial + 1) % MAX_PIC_ENTRIES;
    *trial = (OvmTrial){.signature = sig};
    return trial;
}

/* Two successive pairs of actual invocations. Minima reduce sensitivity to
 * one-time IC setup. Never run a second implementation of the same call. */
static void ovm_observe(OvmTrial *trial, uint64_t elapsed, uint8_t misses) {
    if (!(trial->samples & 1) && misses == 16) trial->miss_samples++;
    uint64_t *best = (trial->samples & 1) ? &trial->python_min : &trial->native_min;
    if (!*best || elapsed < *best) *best = elapsed;
    if (++trial->samples == 4) {
        trial->cooling = trial->miss_samples == 2 ||
                         trial->native_min >= trial->python_min - trial->python_min / 20;
        trial->miss_samples = 0;
        if (trial->cooling) g_ovm_backoffs++;
        trial->remaining = trial->cooling ? 256 : 1024;
        trial->samples = 0;
        trial->native_min = trial->python_min = 0;
    }
}
#endif

static EPONA_NOINLINE PyObject *za_dispatch_mono_vc(
    PyThreadState *tstate,
    PyFunctionObject *func,
    PyCodeObject *code,
    CodeMeta *meta,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames,
    int nargs
) {
    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }
    if (EPONA_UNLIKELY(!epona_c_stack_has_headroom(tstate))) {
        return &g_fallback_marker;
    }

    SpecState *spec = meta->spec;
#if EPONA_PY_312
    PicEntry *mono = &spec->mono;
    if (EPONA_UNLIKELY(mono->is_prefix))
        return run_prefix(tstate, func, code, meta, args, nargs);
    if (g_object_vm && mono->ctx_fn == run_obj_vm) {
        ObjPlan *plan = (ObjPlan *)mono->ctx_ptr;
        if (nargs != plan->nargs || plan->generation != g_runtime_generation ||
            func->func_builtins != plan->builtins)
            return &g_fallback_marker;
        OvmTrial *trial = ovm_trial(plan, args, nargs);
        int testing = trial->remaining == 0;
        if (!testing) {
            trial->remaining--;
            if (trial->cooling) {
                g_ovm_skipped++;
                return &g_fallback_marker;
            }
        }
        int python_sample = testing && (trial->samples & 1);
        uint64_t signature = trial->signature;
        uint8_t sample = trial->samples;
        PyObject *lib = Py_NewRef(mono->library);
        Py_INCREF(code);
        int timed = g_telemetry_level >= TELEMETRY_SAMPLED && !tls_ovm_sp;
        uint8_t previous_misses = tls_ovm_misses;
        tls_ovm_misses = 0;
        uint64_t start = (testing || timed) ? now_ns() : 0;
        PyObject *res = python_sample
            ? g_default_func_vectorcall((PyObject *)func, args, nargsf, kwnames)
            : ovm_exec_top(plan, tstate, args, nargs, func->func_globals, func->func_closure);
        uint64_t elapsed = (testing || timed) ? now_ns() - start : 0;
        /* The call may have reset the code, replaced it or uninstalled the hook. */
        if (res && testing && trial->signature == signature && trial->samples == sample &&
            !trial->remaining)
            ovm_observe(trial, elapsed, tls_ovm_misses);
        tls_ovm_misses = previous_misses;
        if (res && !python_sample) {
            CodeMeta *live = NULL;
            if (timed) g_ovm_ns += elapsed;
            if (g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
            if (g_hook_enabled && plan->generation == g_runtime_generation &&
                epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&live) == 0 &&
                live == meta && live->spec == spec && spec->mono.library == lib) {
                mono->entry_hits++;
                if (g_telemetry_level >= TELEMETRY_COUNTERS) spec->hits++;
                if (timed) spec->total_native_ns += elapsed;
            }
        }
        if (!res && !python_sample) g_total_exceptions++;
        Py_DECREF(code);
        Py_DECREF(lib);
        return res;
    }
    /* A boxed lookup owns no escaping temporaries and cannot call Python.
     * Its complete guards subsume the generic mono entry's argument checks. */
    if (EPONA_UNLIKELY(g_guarded_objects && mono->ctx_fn == run_guarded_lookup &&
                       spec->pic_count == 1 && !mono->dep_count &&
                       !(spec->guard_mask & ~(GUARD_BIT_GLOBALS | GUARD_BIT_BUILTINS)) &&
                       g_telemetry_level < TELEMETRY_SAMPLED)) {
        GuardedLookup *plan = (GuardedLookup *)mono->ctx_ptr;
        if (nargs == 2 && Py_TYPE(args[0]) == plan->receiver_type &&
            lookup_namespaces_valid(plan, func->func_globals, func->func_builtins)) {
            PyObject *value = lookup_boxed_value(plan, args);
            if (value) {
                mono->entry_hits++;
                if (g_telemetry_level >= TELEMETRY_COUNTERS) {
                    spec->hits++;
                    g_total_native_hits++;
                }
                return value;
            }
            PyErr_Clear();
            spec->guard_fails++;
            g_total_guard_fails++;
            g_total_value_deopts++;
            return &g_fallback_marker;
        }
    }
#endif
    if (EPONA_UNLIKELY(!guards_valid_func(spec, func))) {
        return za_eval_poly_or_miss_vc(func, code, meta, spec, args, nargsf, kwnames, 0, ZA_STATUS_DEP_INVALID, 0);
    }

    PicEntry *ent = &spec->mono;
    ZaGuardStatus mstatus = pic_entry_match(ent, args, nargs);
    if (EPONA_UNLIKELY(mstatus != ZA_STATUS_OK)) {
        return za_eval_poly_or_miss_vc(func, code, meta, spec, args, nargsf, kwnames, 1, mstatus, 1);
    }

    int do_time = (g_telemetry_level >= TELEMETRY_SAMPLED) &&
                  (g_telemetry_level == TELEMETRY_DETAILED || ((spec->hits & 63u) == 0));
    uint64_t t0 = EPONA_UNLIKELY(do_time) ? now_ns() : 0;
    PyObject *res = NULL;
    int guard_failed = 0;

    ZigNativeFn native_fn = ent->native_fn;
    ZaCtxNativeFn ctx_fn = ent->ctx_fn;
    if (EPONA_LIKELY(native_fn != NULL)) {
        PyObject *library = Py_XNewRef(ent->library);
        res = native_fn(args, nargs, func->func_globals, &guard_failed);
        Py_XDECREF(library);
    } else if (EPONA_LIKELY(ctx_fn != NULL)) {
        const void *ctx_ptr = ent->ctx_ptr;
        PyObject *library = Py_XNewRef(ent->library);
        res = ctx_fn(ctx_ptr, args, nargs, func->func_globals, &guard_failed);
        Py_XDECREF(library);
    } else if (ent->py_callable != NULL) {
        PyObject *callable = Py_NewRef(ent->py_callable);
        res = PyObject_Vectorcall(callable, args, (size_t)nargs, NULL);
        Py_DECREF(callable);
        if (res != NULL && g_fallback_sentinel != NULL && res == g_fallback_sentinel) {
            Py_DECREF(res);
            res = NULL;
            guard_failed = 1;
        }
    } else {
        guard_failed = 1;
    }

    if (EPONA_LIKELY(!guard_failed)) {
        ent->entry_hits++;
        if (g_telemetry_level >= TELEMETRY_COUNTERS) {
            spec->hits++;
            g_total_native_hits++;
            if (EPONA_UNLIKELY(do_time)) {
                uint64_t dt = now_ns() - t0;
                spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
            }
        }
        return res;
    }
    if (EPONA_UNLIKELY(PyErr_Occurred() != NULL)) {
        g_total_exceptions++;
        return NULL;
    }
    return za_eval_poly_or_miss_vc(func, code, meta, spec, args, nargsf, kwnames, 1, ZA_STATUS_VALUE_DEOPT, 1);
}

static PyObject *za_func_vectorcall(
    PyObject *func_obj,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
) {
    PyFunctionObject *func = (PyFunctionObject *)func_obj;
    PyCodeObject *code = (PyCodeObject *)func->func_code;
    Py_ssize_t nargs = PyVectorcall_NARGS(nargsf);

    if (EPONA_UNLIKELY(func->func_version != 0)) {
        PyFunction_SetVectorcall(func, za_func_vectorcall);
    }

    if (EPONA_UNLIKELY(
            !g_hook_enabled || kwnames != NULL ||
            nargs != code->co_argcount ||
            in_hook_callback())) {
        if (kwnames != NULL || nargs != code->co_argcount) {
            mark_admission(code, ADMISSION_CALL_SHAPE);
            if (g_hook_enabled && !in_hook_callback()) {
                CodeMeta *sm = NULL;
                if (code->co_extra != NULL) {
                    if (epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&sm) < 0) {
                        PyErr_Clear();
                        sm = NULL;
                    }
                }
                if (sm == NULL) {
                    sm = (CodeMeta *)calloc(1, sizeof(CodeMeta));
                    if (sm != NULL) {
                        sm->generation = g_runtime_generation;
                        sm->state = STATE_COLD;
                        sm->flags = META_FLAG_VC_HOOKED;
                        sm->retries = 1;
                        if (epona_code_set_extra((PyObject *)code, g_extra_idx, sm) < 0) {
                            PyErr_Clear();
                            free(sm);
                        }
                    }
                } else if (sm != &g_ineligible_sentinel &&
                           sm->generation == g_runtime_generation &&
                           sm->state == STATE_COLD &&
                           (sm->spec == NULL || sm->spec->pic_count == 0)) {
                    if (++sm->retries >= 16) {
                        unhook_function(func);
                    }
                }
            }
        }
        return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
    }

    PyThreadState *tstate = PyThreadState_Get();
    if (EPONA_UNLIKELY(
            tstate->interp != g_installed_interp ||
            epona_tracing_active(tstate) ||
            epona_monitoring_active(tstate, code))) {
        return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
    }

    CodeMeta *meta = NULL;
    if (EPONA_LIKELY(code->co_extra != NULL)) {
        if (EPONA_UNLIKELY(epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&meta) < 0)) {
            PyErr_Clear();
            return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
        }
    }

    if (EPONA_UNLIKELY(meta && (meta->flags & (META_FLAG_TINY_SCAN | META_FLAG_DEOPT_WAIT)) &&
                       meta->generation == g_runtime_generation)) {
        if (meta->flags & META_FLAG_TINY_SCAN) {
            if (nargs && (size_t)exact_sequence_size(args[0]) < 32)
                return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
            meta->flags &= ~META_FLAG_TINY_SCAN;
        }
        if ((meta->flags & META_FLAG_DEOPT_WAIT) && meta->state == STATE_BLACKLISTED &&
            meta->spec) {
            if (meta->spec->pic_count) {
                if (meta->spec->rej_sig_hits && --meta->spec->rej_sig_hits)
                    return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
                meta->state = STATE_SPECIALIZED;
            } else {
                if (sig_is_rejected(meta->spec, compute_sig_hash(args, (int)nargs)))
                    return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
                meta->spec->rej_sig_hits = 0;
                meta->state = STATE_COLD;
            }
            meta->flags &= ~META_FLAG_DEOPT_WAIT;
        }
    }
    if (EPONA_LIKELY(meta != NULL && meta != &g_ineligible_sentinel &&
                     meta->generation == g_runtime_generation &&
                     meta->state == STATE_SPECIALIZED)) {
        /* 8*8 pairs cannot pay even the fixed preparation cost. No native
         * entry can run, so leave the entire invocation to CPython. */
        if (nargs == 2 && meta->spec && meta->spec->pic_count == 1 &&
            meta->spec->mono.batch_guard > 0 &&
            (size_t)exact_sequence_size(args[0]) <= 8 &&
            (size_t)exact_sequence_size(args[1]) <= 8) {
            if (g_telemetry_level >= TELEMETRY_COUNTERS) g_total_eval_calls++;
            meta->spec->guard_fails++;
            g_total_guard_fails++;
            g_total_value_deopts++;
            return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
        }
        PyObject *res = za_dispatch_mono_vc(tstate, func, code, meta, args, nargsf, kwnames, (int)nargs);
        if (EPONA_LIKELY(res != &g_fallback_marker)) {
            return res;
        }
        return g_default_func_vectorcall(func_obj, args, nargsf, kwnames);
    }
    return za_eval_cold_vc(func, code, meta, args, nargsf, kwnames);
}
#endif /* EPONA_HAS_FUNC_WATCHERS */

/* =========================================================================
 * Python Management API
 * ========================================================================= */

static void ensure_watchers(void) {
#if EPONA_HAS_WATCHERS
    if (g_dict_watcher_id < 0) {
        g_dict_watcher_id = PyDict_AddWatcher(dict_watch_callback);
    }
    if (g_type_watcher_id < 0) {
        g_type_watcher_id = PyType_AddWatcher(type_watch_callback);
    }
#endif
#if EPONA_HAS_FUNC_WATCHERS
    if (g_default_func_vectorcall == NULL) {
        PyCodeObject *probe_code = PyCode_NewEmpty("<epona>", "_vc_probe", 1);
        PyObject *probe_globals = PyDict_New();
        if (probe_code && probe_globals) {
            PyObject *probe_fn = PyFunction_New((PyObject *)probe_code, probe_globals);
            if (probe_fn) {
                vectorcallfunc vc = ((PyFunctionObject *)probe_fn)->vectorcall;
                if (vc != NULL && vc != za_func_vectorcall) {
                    g_default_func_vectorcall = vc;
                }
                Py_DECREF(probe_fn);
            }
        }
        Py_XDECREF(probe_code);
        Py_XDECREF(probe_globals);
        if (PyErr_Occurred()) PyErr_Clear();
    }
    if (g_func_watcher_id < 0) {
        g_func_watcher_id = PyFunction_AddWatcher(func_watch_callback);
    }
#endif
}

static uint8_t register_guards(
    PyObject *globals_dict,
    PyObject *builtins_dict,
    PyObject *watched_global_keys,
    int watch_builtins,
    PyObject *watched_types,
    DictEpoch **out_globals_epoch,
    DictEpoch **out_builtins_epoch
) {
    ensure_watchers();
    uint8_t mask = 0;
    *out_globals_epoch = NULL;
    *out_builtins_epoch = NULL;

    if (watched_global_keys != NULL && watched_global_keys != Py_None) {
        PyObject *seq = PySequence_Fast(watched_global_keys, "watched_global_keys must be a sequence");
        if (seq) {
            Py_ssize_t n = PySequence_Fast_GET_SIZE(seq);
            if (n > 0 && PyDict_Check(globals_dict)) {
#if EPONA_HAS_WATCHERS
                DictEpoch *ge = dict_table_get_or_create(globals_dict, 0);
                if (ge) {
                    for (Py_ssize_t i = 0; i < n; i++) {
                        dict_epoch_add_key(ge, PySequence_Fast_GET_ITEM(seq, i));
                    }
                    *out_globals_epoch = ge;
                }
#endif
                mask |= GUARD_BIT_GLOBALS;
            }
            Py_DECREF(seq);
        } else {
            PyErr_Clear();
        }
    }
    if (watch_builtins && PyDict_Check(builtins_dict)) {
#if EPONA_HAS_WATCHERS
        DictEpoch *be = dict_table_get_or_create(builtins_dict, 1);
        *out_builtins_epoch = be;
#endif
        mask |= GUARD_BIT_BUILTINS;
    }
    if (watched_types != NULL && watched_types != Py_None) {
        PyObject *seq = PySequence_Fast(watched_types, "watched_types must be a sequence");
        if (seq) {
            Py_ssize_t n = PySequence_Fast_GET_SIZE(seq);
            if (n > 0) {
#if EPONA_HAS_WATCHERS
                if (g_type_watcher_id >= 0) {
                    for (Py_ssize_t i = 0; i < n; i++) {
                        PyObject *t = PySequence_Fast_GET_ITEM(seq, i);
                        if (PyType_Check(t)) PyType_Watch(g_type_watcher_id, t);
                    }
                    mask |= GUARD_BIT_TYPES;
                }
#else
                mask |= GUARD_BIT_TYPES;
#endif
            }
            Py_DECREF(seq);
        } else {
            PyErr_Clear();
        }
    }
    return mask;
}

static int compile_dep_vec(PyObject *dependencies, DepCheck **out_vec, uint16_t *out_count) {
    *out_vec = NULL;
    *out_count = 0;
    if (!dependencies) return 0;
    Py_ssize_t n = PyTuple_GET_SIZE(dependencies);
    if (n <= 0) return 0;
    if (n > 65535) {
        PyErr_SetString(PyExc_ValueError, "too many dependencies");
        return -1;
    }
    ensure_watchers();
    DepCheck *vec = (DepCheck *)calloc((size_t)n, sizeof(DepCheck));
    if (!vec) {
        PyErr_NoMemory();
        return -1;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = PyTuple_GET_ITEM(dependencies, i);
        PyObject *owner = PyTuple_GET_ITEM(item, 0);
        PyObject *key = PyTuple_GET_ITEM(item, 1);
        PyObject *expected = PyTuple_GET_ITEM(item, 2);
        if (PyFunction_Check(owner)) {
            vec[i].kind = DEP_FUNC_CODE;
            vec[i].u.obj.owner = owner;
            vec[i].u.obj.expected = expected;
        } else if (PyCell_Check(owner)) {
            vec[i].kind = DEP_CELL_VAL;
            vec[i].u.obj.owner = owner;
            vec[i].u.obj.expected = expected;
        } else {
#if EPONA_HAS_WATCHERS
            DictEpoch *de = dict_table_get_or_create(owner, 0);
            if (!de) {
                for (Py_ssize_t j = 0; j < i; j++) {
                    if (vec[j].kind == DEP_DICT_EPOCH) dict_epoch_decref(vec[j].u.d.epoch_ref);
                }
                free(vec);
                PyErr_NoMemory();
                return -1;
            }
            dict_epoch_add_key(de, key);
            dict_epoch_incref(de);
            vec[i].kind = DEP_DICT_EPOCH;
            vec[i].u.d.epoch_ref = de;
            /* Verify current value under GIL right now; if stale already, force epoch mismatch */
            PyObject *cur = PyDict_GetItem(owner, key);
            vec[i].u.d.expected_epoch = (cur == expected) ? de->epoch : (de->epoch - 1);
#else
            vec[i].kind = DEP_DICT_EPOCH;
            vec[i].u.d.dict_owner = owner;
            PyObject *cur = PyDict_GetItem(owner, key);
            uint64_t ver = ((PyDictObject *)owner)->ma_version_tag;
            vec[i].u.d.expected_epoch = (cur == expected && ver != 0) ? ver : 0;
#endif
        }
    }
    *out_vec = vec;
    *out_count = (uint16_t)n;
    return 0;
}

static int validate_attach_target(PyCodeObject *code, PyObject *globals_dict, PyObject *builtins_dict, PyObject *arg_types) {
    if (code->co_argcount < 0 || code->co_argcount > 8 || code->co_kwonlyargcount != 0 ||
        (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE |
                           CO_VARARGS | CO_VARKEYWORDS))) {
        PyErr_SetString(PyExc_ValueError, "code object signature exceeds direct attach limits (<=8 positional args, no *args/**kwargs/kwonly/generators)");
        return -1;
    }
    if (!PyDict_Check(globals_dict) || !PyDict_Check(builtins_dict)) {
        PyErr_SetString(PyExc_TypeError, "globals_dict and builtins_dict must be dicts");
        return -1;
    }
    if (arg_types != Py_None) {
        if (!PyTuple_Check(arg_types)) {
            PyErr_SetString(PyExc_TypeError, "arg_types must be a tuple or None");
            return -1;
        }
        if (PyTuple_GET_SIZE(arg_types) != code->co_argcount) {
            PyErr_SetString(PyExc_ValueError, "arg_types length must match co_argcount");
            return -1;
        }
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(arg_types); i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            if (t != Py_None && !PyType_Check(t)) {
                PyErr_SetString(PyExc_TypeError, "arg_types entries must be types or None");
                return -1;
            }
        }
    }
    if (g_extra_idx < 0) {
        g_extra_idx = epona_request_code_extra_index(code_extra_free);
        if (g_extra_idx < 0) return -1;
    }
    return 0;
}

static CodeMeta *ensure_meta_for_write(PyObject *code_obj) {
    CodeMeta *meta = NULL;
    if (epona_code_get_extra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
    if (!meta || meta == &g_ineligible_sentinel) {
        meta = (CodeMeta *)calloc(1, sizeof(CodeMeta));
        if (!meta) {
            PyErr_NoMemory();
            return NULL;
        }
        meta->generation = g_runtime_generation;
        if (epona_code_set_extra(code_obj, g_extra_idx, meta) < 0) {
            free(meta);
            return NULL;
        }
    } else if (meta->generation != g_runtime_generation) {
        reset_code_meta(meta);
    }
    return meta;
}

static int parse_elem_kinds(PyObject *elem_kinds, Py_ssize_t nargs, uint8_t out_ek[8], uint8_t *out_check) {
    memset(out_ek, 0, 8);
    *out_check = 0;
    if (elem_kinds == NULL || elem_kinds == Py_None) return 0;
    if (!PyTuple_Check(elem_kinds)) {
        PyErr_SetString(PyExc_TypeError, "elem_kinds must be a tuple or None");
        return -1;
    }
    if (PyTuple_GET_SIZE(elem_kinds) != nargs) {
        PyErr_SetString(PyExc_ValueError, "elem_kinds length must match co_argcount");
        return -1;
    }
    for (Py_ssize_t i = 0; i < nargs && i < 8; i++) {
        long v = PyLong_AsLong(PyTuple_GET_ITEM(elem_kinds, i));
        if (v == -1 && PyErr_Occurred()) return -1;
        if (v < 0 || v > 6 || v == ELEM_KIND_OTHER) {
            PyErr_SetString(PyExc_ValueError, "elem_kinds values must be in 0..2 or 4..6");
            return -1;
        }
        out_ek[i] = (uint8_t)v;
        if (v != ELEM_KIND_ANY) *out_check = 1;
    }
    return 0;
}

static PicEntry *find_or_alloc_pic_slot(
    SpecState *spec,
    int nargs,
    PyObject *arg_types,
    const uint8_t elem_kinds[8],
    uint8_t check_elem_kinds
) {
    /* Deduplicate identical (guard_types, elem_kinds) entries if re-attached */
    int check_at = (arg_types != Py_None && PyTuple_Check(arg_types));
    for (int i = 0; i < spec->pic_count; i++) {
        PicEntry *ent = spec_pic_entry(spec, i);
        if (ent->nargs != nargs || ent->check_arg_types != check_at ||
            ent->check_elem_kinds != check_elem_kinds) {
            continue;
        }
        int same = 1;
        if (check_at) {
            for (int a = 0; a < nargs && a < 8; a++) {
                PyObject *t = PyTuple_GET_ITEM(arg_types, a);
                PyObject *gt = (t == Py_None) ? NULL : t;
                if (ent->guard_types[a] != gt || ent->elem_kinds[a] != elem_kinds[a]) {
                    same = 0;
                    break;
                }
            }
        }
        if (same) {
            clear_entry(ent);
            return ent;
        }
    }

    if (spec->pic_count == 0) {
        spec->pic_count = 1;
        return &spec->mono;
    }
    if (spec->pic_count >= MAX_PIC_ENTRIES) {
        /* LFU eviction among poly slots (1..MAX_PIC_ENTRIES-1) so hot mono is preserved */
        int victim_idx = 1;
        uint64_t min_hits = spec_pic_entry(spec, 1)->entry_hits;
        for (int i = 2; i < MAX_PIC_ENTRIES; i++) {
            uint64_t h = spec_pic_entry(spec, i)->entry_hits;
            if (h < min_hits) {
                min_hits = h;
                victim_idx = i;
            }
        }
        PicEntry *ent = spec_pic_entry(spec, victim_idx);
        clear_entry(ent);
        return ent;
    }
    int poly_idx = spec->pic_count - 1;
    if (poly_idx >= spec->poly_cap) {
        int new_cap = MAX_PIC_ENTRIES - 1;
        PicEntry *new_poly = (PicEntry *)calloc((size_t)new_cap, sizeof(PicEntry));
        if (!new_poly) {
            PyErr_NoMemory();
            return NULL;
        }
        if (spec->poly) {
            memcpy(new_poly, spec->poly, (size_t)spec->poly_cap * sizeof(PicEntry));
            free(spec->poly);
        }
        spec->poly = new_poly;
        spec->poly_cap = (uint8_t)new_cap;
    }
    spec->pic_count++;
    return &spec->poly[poly_idx];
}

static PyObject *py_install(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "compile_callback", "profile_callback", "fallback_sentinel",
        "hot_threshold", "loop_threshold", "profile_only", "measure_time",
        "telemetry_level", "excluded_prefixes", "compiler_free", "prepared_sequences", "set_algebra",
        "admission_diagnostics", "guarded_objects", "math_callback", "partial_execution", "record_loops",
        "object_vm", "experimental_semantics", NULL
    };
    PyObject *compile_cb = Py_None, *math_cb = Py_None;
    PyObject *profile_cb = Py_None;
    PyObject *fb_sentinel = Py_None;
    unsigned int hot_thresh = 16;
    unsigned int loop_thresh = 2;
    int profile_only = 0;
    int measure_time = 0;
    int telemetry_level = -1;
    PyObject *excluded_prefixes = Py_None;
    int compiler_free = 0;
    int prepared_sequences = 0;
    int set_algebra = 0;
    int admission_diagnostics = 0;
    int guarded_objects = 0, partial_execution = 0, record_loops = 0, object_vm = 0, experimental_semantics = 0;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "|OOOIIppiOpppppOpppp", kwlist,
            &compile_cb, &profile_cb, &fb_sentinel,
            &hot_thresh, &loop_thresh, &profile_only, &measure_time,
            &telemetry_level, &excluded_prefixes, &compiler_free, &prepared_sequences, &set_algebra,
            &admission_diagnostics, &guarded_objects, &math_cb, &partial_execution, &record_loops, &object_vm, &experimental_semantics)) {
        return NULL;
    }

    PyInterpreterState *interp = PyInterpreterState_Get();
    if (PyInterpreterState_GetID(interp) != 0) {
        PyErr_SetString(PyExc_RuntimeError, "_epona_hook only supports the main interpreter (subinterpreters are not supported)");
        return NULL;
    }

    int use_pep523 = 1;
#if EPONA_HAS_FUNC_WATCHERS
    if (!profile_only) {
        use_pep523 = 0;
    }
#endif

    if (use_pep523) {
        _PyFrameEvalFunction existing = _PyInterpreterState_GetEvalFrameFunc(interp);
        if (!g_hook_installed && existing != NULL &&
            existing != _PyEval_EvalFrameDefault && existing != za_eval_frame) {
            PyErr_SetString(PyExc_RuntimeError, "another PEP 523 eval-frame hook is already installed");
            return NULL;
        }
    }

    if (g_extra_idx < 0) {
        g_extra_idx = epona_request_code_extra_index(code_extra_free);
        if (g_extra_idx < 0) return NULL;
    }
    if (admission_diagnostics && g_admission_extra < 0) {
        g_admission_extra = epona_request_code_extra_index(free);
        if (g_admission_extra < 0) return NULL;
    }
    ensure_watchers();

    const char *fusion = Py_GETENV("EPONA_SIMD_JSON");
    json_regions = fusion && strcmp(fusion,"1")==0;
    Py_XSETREF(g_math_callback, math_cb == Py_None ? NULL : Py_NewRef(math_cb));
    Py_XDECREF(g_compile_callback);
    g_compile_callback = (compile_cb == Py_None) ? NULL : Py_NewRef(compile_cb);
    Py_XDECREF(g_profile_callback);
    g_profile_callback = (profile_cb == Py_None) ? NULL : Py_NewRef(profile_cb);
    Py_XDECREF(g_fallback_sentinel);
    g_fallback_sentinel = (fb_sentinel == Py_None) ? NULL : Py_NewRef(fb_sentinel);
    Py_CLEAR(g_excluded_prefixes);
    if (excluded_prefixes != Py_None) {
        PyObject *tup = PySequence_Tuple(excluded_prefixes);
        if (!tup) return NULL;
        g_excluded_prefixes = tup;
    }

    g_hot_threshold = hot_thresh;
    g_loop_threshold = loop_thresh;
    g_profile_only = profile_only;
    g_compiler_free = compiler_free;
    g_prepared_sequences = prepared_sequences;
    g_set_algebra = set_algebra;
    g_partial_execution = partial_execution && compiler_free && !use_pep523 && EPONA_PY_312;
    g_guarded_objects = guarded_objects && EPONA_PY_312;
    g_record_loops = record_loops && EPONA_PY_312;
    g_object_vm = object_vm && EPONA_PY_312;
    g_experimental_semantics = experimental_semantics;
    g_admission_diagnostics = admission_diagnostics;
    if (telemetry_level >= TELEMETRY_OFF && telemetry_level <= TELEMETRY_DETAILED) {
        g_telemetry_level = telemetry_level;
    } else {
        g_telemetry_level = measure_time ? TELEMETRY_DETAILED : TELEMETRY_COUNTERS;
    }
    if (admission_diagnostics && g_telemetry_level == TELEMETRY_OFF) g_telemetry_level = TELEMETRY_COUNTERS;
    g_installed_interp = interp;
    g_runtime_generation++;

#if EPONA_HAS_FUNC_WATCHERS
    if (!use_pep523) {
        if (g_hook_installed) {
            if (_PyInterpreterState_GetEvalFrameFunc(interp) == za_eval_frame) {
                _PyInterpreterState_SetEvalFrameFunc(interp, NULL);
            }
            g_hook_installed = 0;
        }
        g_vc_mode = 1;
        g_hook_enabled = 1;
        scan_existing_functions(NULL);
        Py_RETURN_NONE;
    }
    if (g_vc_mode) {
        unhook_all_functions();
        g_vc_mode = 0;
    }
#endif

    if (!g_hook_installed) {
        _PyInterpreterState_SetEvalFrameFunc(interp, za_eval_frame);
        g_hook_installed = 1;
    }
    g_hook_enabled = 1;
    Py_RETURN_NONE;
}

static PyObject *py_uninstall(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    g_hook_enabled = 0;
    g_admission_diagnostics = 0;
    g_runtime_generation++;
    g_ovm_plan_epoch++;
#if EPONA_PY_312
    dc_uninstall_internal();
    csv_uninstall_internal();
#endif
#if EPONA_HAS_FUNC_WATCHERS
    if (g_vc_mode) {
        unhook_all_functions();
        g_vc_mode = 0;
    }
#endif
    if (g_hook_installed) {
        PyInterpreterState *interp = PyInterpreterState_Get();
        if (_PyInterpreterState_GetEvalFrameFunc(interp) == za_eval_frame) {
            _PyInterpreterState_SetEvalFrameFunc(interp, NULL);
        }
        g_hook_installed = 0;
    }
    g_installed_interp = NULL;
    Py_CLEAR(g_math_callback);
    Py_CLEAR(g_compile_callback);
    Py_CLEAR(g_profile_callback);
    Py_CLEAR(g_fallback_sentinel);
    Py_CLEAR(g_excluded_prefixes);
    Py_RETURN_NONE;
}

static PyObject *py_set_enabled(PyObject *self, PyObject *arg) {
    (void)self;
    int en = PyObject_IsTrue(arg);
    if (en < 0) return NULL;
    g_hook_enabled = en;
    Py_RETURN_NONE;
}

static void bind_spec_epochs(
    SpecState *spec,
    uint8_t mask,
    PyObject *globals_dict,
    PyObject *builtins_dict,
    DictEpoch *ge,
    DictEpoch *be
) {
    spec->guard_mask |= mask;
    spec->expected_globals = globals_dict;
    spec->expected_builtins = builtins_dict;
#if EPONA_HAS_WATCHERS
    if ((mask & GUARD_BIT_GLOBALS) != 0 && ge != NULL) {
        dict_epoch_incref(ge);
        dict_epoch_decref(spec->globals_epoch);
        spec->globals_epoch = ge;
        spec->expected_globals_ver = ge->epoch;
    }
    if ((mask & GUARD_BIT_BUILTINS) != 0 && be != NULL) {
        dict_epoch_incref(be);
        dict_epoch_decref(spec->builtins_epoch);
        spec->builtins_epoch = be;
        spec->expected_builtins_ver = be->epoch;
    }
#else
    (void)ge;
    (void)be;
    if ((mask & GUARD_BIT_GLOBALS) != 0 && PyDict_CheckExact(globals_dict)) {
        spec->expected_globals_ver = ((PyDictObject *)globals_dict)->ma_version_tag;
    }
    if ((mask & GUARD_BIT_BUILTINS) != 0 && PyDict_CheckExact(builtins_dict)) {
        spec->expected_builtins_ver = ((PyDictObject *)builtins_dict)->ma_version_tag;
    }
#endif
    spec->expected_types_ver = g_types_version;
}

#include "fast_kernel_match.h"

static PyObject *py_attach_native(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "so_path", "sym_name", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "closure_func", "dependencies", "elem_kinds", NULL
    };
    PyObject *code_obj = NULL;
    const char *so_path = NULL;
    const char *sym_name = NULL;
    PyObject *globals_dict = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *arg_types = Py_None;
    PyObject *watched_global_keys = Py_None;
    int watch_builtins = 0;
    PyObject *watched_types = Py_None;
    PyObject *closure_func = Py_None;
    PyObject *dependencies = NULL;
    PyObject *elem_kinds_obj = Py_None;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!ssOO|OOpOOO!O", kwlist,
            &PyCode_Type, &code_obj, &so_path, &sym_name,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types,
            &closure_func, &PyTuple_Type, &dependencies, &elem_kinds_obj)) {
        return NULL;
    }

    if (validate_attach_target((PyCodeObject *)code_obj, globals_dict, builtins_dict, arg_types) < 0) {
        return NULL;
    }
    uint8_t parsed_ek[8];
    uint8_t check_ek = 0;
    if (parse_elem_kinds(elem_kinds_obj, ((PyCodeObject *)code_obj)->co_argcount, parsed_ek, &check_ek) < 0) {
        return NULL;
    }

    if (dependencies) {
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(dependencies); i++) {
            PyObject *item = PyTuple_GET_ITEM(dependencies, i);
            if (!PyTuple_CheckExact(item) || PyTuple_GET_SIZE(item) != 3 ||
                !(PyFunction_Check(PyTuple_GET_ITEM(item, 0)) || PyCell_Check(PyTuple_GET_ITEM(item, 0)) ||
                  (PyDict_CheckExact(PyTuple_GET_ITEM(item, 0)) && PyUnicode_CheckExact(PyTuple_GET_ITEM(item, 1))))) {
                PyErr_SetString(PyExc_ValueError, "invalid native dependency");
                return NULL;
            }
        }
    }

    char dl_err[256];
    void *handle = epona_dlopen(so_path, dl_err, sizeof(dl_err));
    if (!handle) {
        PyErr_Format(PyExc_RuntimeError, "dlopen(%s) failed: %s", so_path, dl_err);
        return NULL;
    }
    void *sym = epona_dlsym(handle, sym_name, dl_err, sizeof(dl_err));
    if (!sym) {
        epona_dlclose(handle);
        PyErr_Format(PyExc_RuntimeError, "dlsym(%s) failed: %s", sym_name, dl_err);
        return NULL;
    }
    PyObject *library = PyCapsule_New(handle, "epona.library", close_library);
    if (!library) {
        epona_dlclose(handle);
        return NULL;
    }

    DepCheck *dep_vec = NULL;
    uint16_t dep_count = 0;
    if (compile_dep_vec(dependencies, &dep_vec, &dep_count) < 0) {
        Py_DECREF(library);
        return NULL;
    }

    DictEpoch *ge = NULL;
    DictEpoch *be = NULL;
    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types, &ge, &be);
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) {
        if (dep_vec) {
#if EPONA_HAS_WATCHERS
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
#endif
            free(dep_vec);
        }
        Py_DECREF(library);
        return NULL;
    }
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) {
            if (dep_vec) {
#if EPONA_HAS_WATCHERS
                for (uint16_t i = 0; i < dep_count; i++) {
                    if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
                }
#endif
                free(dep_vec);
            }
            Py_DECREF(library);
            return PyErr_NoMemory();
        }
    }
    SpecState *spec = meta->spec;

    if (closure_func != Py_None && PyFunction_Check(closure_func)) {
        PyObject *closure = PyFunction_GetClosure(closure_func);
        if (closure && PyTuple_Check(closure)) {
            Py_ssize_t nc = PyTuple_GET_SIZE(closure);
            if (nc > 0 && nc <= MAX_CLOSURE_GUARDS) {
                spec->expected_funcobj = closure_func;
                spec->closure_guard_count = (uint8_t)nc;
                for (Py_ssize_t i = 0; i < nc; i++) {
                    PyObject *cell = PyTuple_GET_ITEM(closure, i);
                    spec->expected_cell_vals[i] = PyCell_Check(cell) ? PyCell_GET(cell) : NULL;
                }
                mask |= GUARD_BIT_CLOSURE;
            }
        }
    }

    int nargs = ((PyCodeObject *)code_obj)->co_argcount;
    PicEntry *ent = find_or_alloc_pic_slot(spec, nargs, arg_types, parsed_ek, check_ek);
    if (!ent) {
        if (dep_vec) {
#if EPONA_HAS_WATCHERS
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
#endif
            free(dep_vec);
        }
        Py_DECREF(library);
        return NULL;
    }
    memset(ent, 0, sizeof(*ent));
    ent->native_fn = (ZigNativeFn)sym;
    ent->library = library;
    ent->dependencies = dependencies && PyTuple_GET_SIZE(dependencies) ? Py_NewRef(dependencies) : NULL;
    ent->dep_vec = dep_vec;
    ent->dep_count = dep_count;
    ent->nargs = (uint8_t)nargs;
    ent->check_elem_kinds = check_ek;
    memcpy(ent->elem_kinds, parsed_ek, 8);
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    bind_spec_epochs(spec, mask, globals_dict, builtins_dict, ge, be);
    meta->state = STATE_SPECIALIZED;
#if EPONA_HAS_FUNC_WATCHERS
    if (g_vc_mode && !(meta->flags & META_FLAG_VC_HOOKED)) {
        scan_existing_functions((PyCodeObject *)code_obj);
        meta->flags |= META_FLAG_VC_HOOKED;
    }
#endif
    Py_RETURN_NONE;
}

static PyObject *py_attach_callable(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "callable", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "elem_kinds", "batch_guard", "closure_func", NULL
    };
    PyObject *code_obj = NULL;
    PyObject *callable = NULL;
    PyObject *globals_dict = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *arg_types = Py_None;
    PyObject *watched_global_keys = Py_None;
    int watch_builtins = 0, batch_guard = 0;
    PyObject *watched_types = Py_None;
    PyObject *elem_kinds_obj = Py_None;
    PyObject *closure_func = Py_None;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!OOO|OOpOOiO", kwlist,
            &PyCode_Type, &code_obj, &callable,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types, &elem_kinds_obj, &batch_guard, &closure_func)) {
        return NULL;
    }

    int zipped = batch_guard == 64 + AG_QUADRATIC || batch_guard == 64 + AG_PIECE;
    if (batch_guard && (((PyCodeObject *)code_obj)->co_argcount != (zipped ? 3 : (batch_guard == -2 || batch_guard == -3 || batch_guard == -6) ? 1 : 2) ||
                        batch_guard < -7 || (!zipped && batch_guard > 2 * (AG_ANTI + 1)))) {
        PyErr_SetString(PyExc_ValueError, "invalid prepared batch guard");
        return NULL;
    }
    if (!PyCallable_Check(callable)) {
        PyErr_SetString(PyExc_TypeError, "callable must be callable");
        return NULL;
    }
    if (validate_attach_target((PyCodeObject *)code_obj, globals_dict, builtins_dict, arg_types) < 0) {
        return NULL;
    }
    uint8_t parsed_ek[8];
    uint8_t check_ek = 0;
    if (parse_elem_kinds(elem_kinds_obj, ((PyCodeObject *)code_obj)->co_argcount, parsed_ek, &check_ek) < 0) {
        return NULL;
    }

    DictEpoch *ge = NULL;
    DictEpoch *be = NULL;
    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types, &ge, &be);
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) return NULL;
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) return PyErr_NoMemory();
    }
    SpecState *spec = meta->spec;

    if (closure_func != Py_None && PyFunction_Check(closure_func)) {
        PyObject *closure = PyFunction_GetClosure(closure_func);
        if (closure && PyTuple_Check(closure)) {
            Py_ssize_t nc = PyTuple_GET_SIZE(closure);
            if (nc > 0 && nc <= MAX_CLOSURE_GUARDS) {
                spec->expected_funcobj = closure_func;
                spec->closure_guard_count = (uint8_t)nc;
                for (Py_ssize_t i = 0; i < nc; i++) {
                    PyObject *cell = PyTuple_GET_ITEM(closure, i);
                    spec->expected_cell_vals[i] = PyCell_Check(cell) ? PyCell_GET(cell) : NULL;
                }
                mask |= GUARD_BIT_CLOSURE;
            }
        }
    }

    int nargs = ((PyCodeObject *)code_obj)->co_argcount;
    PicEntry *ent = find_or_alloc_pic_slot(spec, nargs, arg_types, parsed_ek, check_ek);
    if (!ent) return NULL;
    memset(ent, 0, sizeof(*ent));
    ent->batch_guard = (int8_t)batch_guard;
    ent->py_callable = Py_NewRef(callable);
    ent->nargs = (uint8_t)nargs;
    ent->check_elem_kinds = check_ek;
    memcpy(ent->elem_kinds, parsed_ek, 8);
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    bind_spec_epochs(spec, mask, globals_dict, builtins_dict, ge, be);
    meta->state = STATE_SPECIALIZED;
#if EPONA_HAS_FUNC_WATCHERS
    if (g_vc_mode && !(meta->flags & META_FLAG_VC_HOOKED)) {
        scan_existing_functions((PyCodeObject *)code_obj);
        meta->flags |= META_FLAG_VC_HOOKED;
    }
#endif
    Py_RETURN_NONE;
}

static PyObject *py_attach_native_capsule(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "capsule", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "elem_kinds", "closure_func", "dependencies", NULL
    };
    PyObject *code_obj = NULL;
    PyObject *capsule = NULL;
    PyObject *globals_dict = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *arg_types = Py_None;
    PyObject *watched_global_keys = Py_None;
    int watch_builtins = 0;
    PyObject *watched_types = Py_None;
    PyObject *elem_kinds_obj = Py_None;
    PyObject *closure_func = Py_None;
    PyObject *dependencies = Py_None;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!OOO|OOpOOOO", kwlist,
            &PyCode_Type, &code_obj, &capsule,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types,
            &elem_kinds_obj, &closure_func, &dependencies)) {
        return NULL;
    }

    void *fn = NULL;
    ZaCtxNativeFn ctx_fn = NULL;
    const void *ctx_ptr = NULL;
    int prefix = 0;
#if EPONA_PY_312
    if (PyCapsule_IsValid(capsule, EPONA_PREFIX_CAP)) {
        ctx_ptr = PyCapsule_GetPointer(capsule, EPONA_PREFIX_CAP);
        if (!ctx_ptr || !prefix_shape((PyCodeObject *)code_obj, ctx_ptr)) {
            PyErr_SetString(PyExc_ValueError, "invalid scalar prefix boundary");
            return NULL;
        }
        prefix = 1;
    } else
#endif
    if (PyCapsule_IsValid(capsule, "epona.native_fn")) {
        fn = PyCapsule_GetPointer(capsule, "epona.native_fn");
        if (!fn) return NULL;
    } else if (PyCapsule_IsValid(capsule, "epona.ctx_native_fn")) {
        ZaCtxKernel *kern = (ZaCtxKernel *)PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
        if (!kern || !kern->fn) {
            PyErr_SetString(PyExc_ValueError, "invalid 'epona.ctx_native_fn' capsule");
            return NULL;
        }
        ctx_fn = kern->fn;
        ctx_ptr = kern->ctx;
    } else {
        PyErr_SetString(PyExc_TypeError, "capsule must be a valid 'epona.native_fn' or 'epona.ctx_native_fn' PyCapsule");
        return NULL;
    }
    if (validate_attach_target((PyCodeObject *)code_obj, globals_dict, builtins_dict, arg_types) < 0) {
        return NULL;
    }
    uint8_t parsed_ek[8];
    uint8_t check_ek = 0;
    if (parse_elem_kinds(elem_kinds_obj, ((PyCodeObject *)code_obj)->co_argcount, parsed_ek, &check_ek) < 0) {
        return NULL;
    }

    DepCheck *dep_vec = NULL;
    uint16_t dep_count = 0;
    if (dependencies != Py_None) {
        if (!PyTuple_Check(dependencies)) {
            PyErr_SetString(PyExc_TypeError, "dependencies must be a tuple");
            return NULL;
        }
        if (compile_dep_vec(dependencies, &dep_vec, &dep_count) < 0) {
            return NULL;
        }
    }

    DictEpoch *ge = NULL;
    DictEpoch *be = NULL;
    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types, &ge, &be);
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) {
        if (dep_vec) {
#if EPONA_HAS_WATCHERS
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
#endif
            free(dep_vec);
        }
        return NULL;
    }
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) {
            if (dep_vec) {
#if EPONA_HAS_WATCHERS
                for (uint16_t i = 0; i < dep_count; i++) {
                    if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
                }
#endif
                free(dep_vec);
            }
            return PyErr_NoMemory();
        }
    }
    SpecState *spec = meta->spec;

    if (closure_func != Py_None && PyFunction_Check(closure_func)) {
        PyObject *closure = PyFunction_GetClosure(closure_func);
        if (closure && PyTuple_Check(closure)) {
            Py_ssize_t nc = PyTuple_GET_SIZE(closure);
            if (nc > 0 && nc <= MAX_CLOSURE_GUARDS) {
                spec->expected_funcobj = closure_func;
                spec->closure_guard_count = (uint8_t)nc;
                for (Py_ssize_t i = 0; i < nc; i++) {
                    PyObject *cell = PyTuple_GET_ITEM(closure, i);
                    spec->expected_cell_vals[i] = PyCell_Check(cell) ? PyCell_GET(cell) : NULL;
                }
                mask |= GUARD_BIT_CLOSURE;
            }
        }
    }

    int nargs = ((PyCodeObject *)code_obj)->co_argcount;
    PicEntry *ent = find_or_alloc_pic_slot(spec, nargs, arg_types, parsed_ek, check_ek);
    if (!ent) {
        if (dep_vec) {
#if EPONA_HAS_WATCHERS
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
#endif
            free(dep_vec);
        }
        return NULL;
    }
    memset(ent, 0, sizeof(*ent));
    ent->native_fn = (ZigNativeFn)fn;
    ent->ctx_fn = ctx_fn;
    ent->ctx_ptr = ctx_ptr;
    ent->is_prefix = (uint8_t)prefix;
    ent->library = Py_NewRef(capsule);
    ent->dependencies = (dependencies != Py_None && PyTuple_GET_SIZE(dependencies)) ? Py_NewRef(dependencies) : NULL;
    ent->dep_vec = dep_vec;
    ent->dep_count = dep_count;
    ent->nargs = (uint8_t)nargs;
    ent->check_elem_kinds = check_ek;
    memcpy(ent->elem_kinds, parsed_ek, 8);
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    bind_spec_epochs(spec, mask, globals_dict, builtins_dict, ge, be);
    meta->state = STATE_SPECIALIZED;
#if EPONA_HAS_FUNC_WATCHERS
    if (g_vc_mode && !(meta->flags & META_FLAG_VC_HOOKED)) {
        scan_existing_functions((PyCodeObject *)code_obj);
        meta->flags |= META_FLAG_VC_HOOKED;
    }
#endif
    Py_RETURN_NONE;
}

static PyObject *py_reject_signature(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *code_obj = NULL;
    PyObject *sample_args = NULL;
    if (!PyArg_ParseTuple(args, "O!O!", &PyCode_Type, &code_obj, &PyTuple_Type, &sample_args)) {
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) return NULL;
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) return PyErr_NoMemory();
    }
    SpecState *spec = meta->spec;
    int nargs = (int)PyTuple_GET_SIZE(sample_args);
    if (nargs > 8) nargs = 8;
    PyObject *items[8];
    for (int i = 0; i < nargs; i++) items[i] = PyTuple_GET_ITEM(sample_args, i);
    uint64_t sh = compute_sig_hash(items, nargs);
    g_total_sig_rejections++;

    if (!sig_is_rejected(spec, sh)) {
        if (spec->rejected_sig_count < MAX_REJECTED_SIGS) {
            spec->rejected_sigs[spec->rejected_sig_count++] = sh;
        } else {
            /* Bounded table full: if no specialized PIC entries exist at all, blacklist megamorphic cold code. */
            if (spec->pic_count == 0) {
                free_spec_state(spec);
                meta->spec = NULL;
                meta->state = STATE_BLACKLISTED;
                Py_RETURN_NONE;
            }
            spec->rejected_sigs[MAX_REJECTED_SIGS - 1] = sh;
        }
    }
    meta->state = (spec->pic_count > 0) ? STATE_SPECIALIZED : STATE_COLD;
    Py_RETURN_NONE;
}

static PyObject *py_blacklist_code(PyObject *self, PyObject *code_obj) {
    (void)self;
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) return NULL;
    if (meta->spec) {
        free_spec_state(meta->spec);
        meta->spec = NULL;
    }
    meta->state = STATE_BLACKLISTED;
    Py_RETURN_NONE;
}

static PyObject *py_reset_code(PyObject *self, PyObject *code_obj) {
    (void)self;
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeMeta *meta = NULL;
    if (epona_code_get_extra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
    if (meta && meta != &g_ineligible_sentinel) {
        reset_code_meta(meta);
    }
    Py_RETURN_NONE;
}

static PyObject *py_code_stats(PyObject *self, PyObject *code_obj) {
    (void)self;
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeMeta *meta = NULL;
    if (epona_code_get_extra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
    if (!meta) Py_RETURN_NONE;
    SpecState *spec = meta->spec;
    return Py_BuildValue(
        "{s:I, s:I, s:I, s:I, s:K, s:K, s:K}",
        "call_count", meta->call_count,
        "state", (unsigned int)meta->state,
        "pic_count", (unsigned int)(spec ? spec->pic_count : 0),
        "rejected_sigs", (unsigned int)(spec ? spec->rejected_sig_count : 0),
        "hits", (unsigned long long)(spec ? spec->hits : 0),
        "guard_fails", (unsigned long long)(spec ? spec->guard_fails : 0),
        "total_native_ns", (unsigned long long)(spec ? spec->total_native_ns : 0)
    );
}

static PyObject *py_meta_sizes(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:n, s:n, s:n, s:n}",
        "code_meta_bytes", (Py_ssize_t)sizeof(CodeMeta),
        "spec_state_bytes", (Py_ssize_t)sizeof(SpecState),
        "pic_entry_bytes", (Py_ssize_t)sizeof(PicEntry),
        "dict_epoch_bytes", (Py_ssize_t)sizeof(DictEpoch)
    );
}

static PyObject *py_admission_status(PyObject *self, PyObject *code_obj) {
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (!g_admission_diagnostics) Py_RETURN_NONE;
    PyCodeObject *code = (PyCodeObject *)code_obj;
    AdmissionTrace *trace = NULL;
    CodeMeta *meta = NULL;
    if (epona_code_get_extra(code_obj, g_admission_extra, (void **)&trace) < 0 ||
        epona_code_get_extra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
    if (meta == &g_ineligible_sentinel || (meta && meta->generation != g_runtime_generation)) meta = NULL;
    const unsigned int flags = trace && trace->generation == g_runtime_generation ? trace->flags : 0;
    EponaScreenDetail detail = {NULL, -1, NULL};
    if (flags & ADMISSION_STATIC) {
        int has_loop;
        epona_code_static_screen_detail(code, g_supported_opcode, &has_loop, &detail);
        if (PyErr_Occurred()) return NULL;
    }
    SpecState *spec = meta ? meta->spec : NULL;
    return Py_BuildValue("{s:I,s:I,s:I,s:K,s:K,s:z,s:i,s:O}",
        "flags", flags, "observed_calls", meta ? meta->call_count : 0,
        "threshold", meta && (meta->flags & META_FLAG_PREFIX) && g_hot_threshold < PREFIX_HOT_CALLS
                     ? PREFIX_HOT_CALLS : meta && (meta->flags & META_FLAG_HAS_LOOP) ? g_loop_threshold : g_hot_threshold,
        "native_hits", (unsigned long long)(spec ? spec->hits : 0),
        "guard_fails", (unsigned long long)(spec ? spec->guard_fails : 0),
        "static_reason", detail.reason, "opcode", detail.opcode,
        "attribute", detail.name ? detail.name : Py_None);
}

static PyObject *py_get_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:n, s:i, s:i}",
        "eval_calls", (unsigned long long)g_total_eval_calls,
        "native_hits", (unsigned long long)g_total_native_hits,
        "guard_fails", (unsigned long long)g_total_guard_fails,
        "invalidations", (unsigned long long)g_total_invalidations,
        "compile_triggers", (unsigned long long)g_total_compile_triggers,
        "fast_kernel_matches", (unsigned long long)g_total_fast_kernel_matches,
        "type_mismatches", (unsigned long long)g_total_type_mismatches,
        "repr_mismatches", (unsigned long long)g_total_repr_mismatches,
        "value_deopts", (unsigned long long)g_total_value_deopts,
        "dep_invalidations", (unsigned long long)g_total_dep_invalidations,
        "frame_ineligible", (unsigned long long)g_total_frame_ineligible,
        "exceptions", (unsigned long long)g_total_exceptions,
        "pic_promotions", (unsigned long long)g_total_pic_promotions,
        "sig_rejections", (unsigned long long)g_total_sig_rejections,
        "globals_version", (unsigned long long)g_globals_version,
        "builtins_version", (unsigned long long)g_builtins_version,
        "types_version", (unsigned long long)g_types_version,
        "watched_dicts_count", (Py_ssize_t)g_dict_table_count,
        "enabled", g_hook_enabled,
        "telemetry_level", g_telemetry_level
    );
}

static PyObject *py_reset_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
#if EPONA_PY_312
    prefix_hits = prefix_rejects = prefix_deopts = 0;
    prefix_guard_ns = prefix_vm_ns = prefix_box_ns = 0;
#endif
    g_total_eval_calls = 0;
    g_total_native_hits = 0;
    g_total_guard_fails = 0;
    g_total_invalidations = 0;
    g_total_compile_triggers = 0;
    g_total_fast_kernel_matches = 0;
    g_total_type_mismatches = 0;
    g_total_repr_mismatches = 0;
    g_total_value_deopts = 0;
    g_total_dep_invalidations = 0;
    g_total_frame_ineligible = 0;
    g_total_exceptions = 0;
    g_total_pic_promotions = 0;
    g_total_sig_rejections = 0;
#if EPONA_PY_312
    g_ovm_entries = g_ovm_exits = g_ovm_backoffs = g_ovm_skipped = g_ovm_ns = 0;
    g_ovm_attr_misses = 0;
    g_ovm_store_misses = 0;
    g_ovm_method_misses = 0;
    g_ovm_call_slow = 0;
    g_ovm_binop_slow = 0;
    g_ovm_cmp_slow = 0;
    g_dc_ctx.hits = 0;
    g_dc_ctx.fallbacks = 0;
    g_csv_ctx.hits = 0;
    g_csv_ctx.fallbacks = 0;
#endif
    Py_RETURN_NONE;
}

static PyMethodDef hook_methods[] = {
    {"_json_validate", ep_json_validate, METH_O, NULL},
    {"_json_provider", ep_json_provider, METH_NOARGS, NULL},
    {"_json_scanner", ep_json_scanner, METH_O, NULL},
#if PY_VERSION_HEX >= 0x030C0000 && PY_VERSION_HEX < 0x030D0000
    {"_json_scanner_known_hash", ep_json_scanner_known_hash, METH_O, NULL},
#endif
    {"_json_stats", ep_json_stats, METH_NOARGS, NULL},
#if EPONA_PY_312
    {"_record_method", py_record_method, METH_VARARGS, NULL},
    {"_record_loop", py_record_loop, METH_VARARGS, NULL},
    {"_record_proj", py_record_proj, METH_VARARGS, NULL},
    {"_make_object_vm", py_make_object_vm, METH_VARARGS, NULL},
    {"_ovm_stats", py_ovm_stats, METH_NOARGS, NULL},
    {"_install_dc_asdict", py_install_dc_asdict, METH_VARARGS, NULL},
    {"_uninstall_dc_asdict", py_uninstall_dc_asdict, METH_NOARGS, NULL},
    {"_dc_asdict_stats", py_dc_asdict_stats, METH_NOARGS, NULL},
    {"_install_csv_dictreader", py_install_csv_dictreader, METH_VARARGS, NULL},
    {"_uninstall_csv_dictreader", py_uninstall_csv_dictreader, METH_NOARGS, NULL},
    {"_csv_dictreader_stats", py_csv_dictreader_stats, METH_NOARGS, NULL},
    {"_guarded_lookup_candidate", py_guarded_lookup_candidate, METH_O, NULL},
    {"_guarded_lookup_kernel", py_guarded_lookup_kernel, METH_VARARGS, NULL},
    {"_guarded_region_kernel", py_guarded_region_kernel, METH_VARARGS, NULL},
#endif
    {"_prepare_set_rows", py_prepare_set_rows, METH_VARARGS, NULL},
    {"_aggregate_cost", py_aggregate_cost, METH_VARARGS, NULL},
    {"_aggregate_provider", py_aggregate_provider, METH_NOARGS, NULL},
    {"_set_admission", py_set_admission, METH_VARARGS, NULL},
    {"_set_provider", py_set_provider, METH_NOARGS, NULL},
    {"install", (PyCFunction)py_install, METH_VARARGS | METH_KEYWORDS, "Install PEP 523 eval-frame hook."},
    {"uninstall", py_uninstall, METH_NOARGS, "Uninstall PEP 523 eval-frame hook."},
    {"set_enabled", py_set_enabled, METH_O, "Enable or pause eval-frame hook."},
    {"attach_native", (PyCFunction)py_attach_native, METH_VARARGS | METH_KEYWORDS, "Attach compiled Zig native function."},
#if EPONA_PY_312
    {"_prefix_candidate", py_prefix_candidate, METH_O, NULL},
    {"partial_stats", py_partial_stats, METH_NOARGS, "Scalar prefix outcomes and detailed timings."},
#endif
    {"attach_native_capsule", (PyCFunction)py_attach_native_capsule, METH_VARARGS | METH_KEYWORDS, "Attach direct C-ABI ZigNativeFn PyCapsule."},
    {"attach_callable", (PyCFunction)py_attach_callable, METH_VARARGS | METH_KEYWORDS, "Attach fast C callable."},
    {"reject_signature", py_reject_signature, METH_VARARGS, "Reject one observed argument signature without blacklisting code."},
    {"blacklist_code", py_blacklist_code, METH_O, "Mark code object as permanently ineligible."},
    {"reset_code", py_reset_code, METH_O, "Reset specialization metadata."},
    {"code_stats", py_code_stats, METH_O, "Return per-code-object telemetry."},
    {"meta_sizes", py_meta_sizes, METH_NOARGS, "Return C metadata structure sizes in bytes."},
    {"get_stats", py_get_stats, METH_NOARGS, "Return global eval-hook telemetry."},
    {"admission_status", py_admission_status, METH_O, "Report opt-in admission marks for a code object."},
    {"reset_stats", py_reset_stats, METH_NOARGS, "Reset global counters."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef hook_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_epona_hook",
    .m_doc = "CPython 3.12 PEP 523 eval-frame hook, fine-grained watchers, and compact monomorphic/PIC dispatcher.",
    .m_size = -1,
    .m_methods = hook_methods,
};

PyMODINIT_FUNC PyInit__epona_hook(void) {
    epona_init_supported_opcodes(g_supported_opcode);
    return PyModule_Create(&hook_module);
}
