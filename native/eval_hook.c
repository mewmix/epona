#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE
#include <Python.h>
#include <opcode.h>
#include <internal/pycore_frame.h>
#include <internal/pycore_interp.h>
#undef Py_BUILD_CORE

#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef Py_GIL_DISABLED
#error "_zigaccel_hook does not support free-threaded CPython builds yet"
#endif

/* =========================================================================
 * Native compiled function ABI (shared with Zig Tier 3 codegen)
 * ========================================================================= */
typedef PyObject *(*ZigNativeFn)(
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
);

#define MAX_PIC_ENTRIES 4
#define MAX_CLOSURE_GUARDS 8
#define MAX_REJECTED_SIGS 8
#define MAX_WATCHED_KEYS_PER_DICT 32

#define ELEM_KIND_ANY   0
#define ELEM_KIND_INT   1
#define ELEM_KIND_FLOAT 2
#define ELEM_KIND_OTHER 3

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
            DictEpoch *epoch_ref;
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
    PyObject *library;          /* Capsule owns the dlopen handle */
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
} PicEntry;

/* Lazily allocated ONLY for code objects that actually specialize or reject signatures.
 * Inlines one monomorphic PicEntry; allocates poly[] only if pic_count > 1. */
typedef struct {
    uint8_t pic_count;
    uint8_t poly_cap;           /* Capacity of poly[] (entries 1..pic_count-1) */
    uint8_t guard_mask;         /* bit 0: globals, bit 1: builtins, bit 2: types, bit 3: closure */
    uint8_t closure_guard_count;
    uint8_t rejected_sig_count;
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

/* Minimal 24-byte cold metadata attached via PyUnstable_Code_SetExtra. */
typedef struct {
    uint64_t generation;
    uint32_t call_count;
    uint8_t state;
    uint8_t flags;
    uint8_t retries;
    uint8_t _pad;
    SpecState *spec;            /* NULL for cold & permanently rejected code! */
} CodeMeta;

/* Zero-allocation static sentinel for statically ineligible code shapes
 * (<module>, generators, coroutines, *args/**kwargs, >8 args). */
static CodeMeta g_ineligible_sentinel = {
    .generation = UINT64_MAX,
    .call_count = 0,
    .state = STATE_BLACKLISTED,
    .flags = 0,
    .retries = 0,
    ._pad = 0,
    .spec = NULL,
};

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
 * Global Hook State & Per-Namespace Event-Driven Watchers (CPython 3.12)
 * ========================================================================= */

static Py_ssize_t g_extra_idx = -1;
static int g_hook_installed = 0;
static int g_hook_enabled = 0;
static PyInterpreterState *g_installed_interp = NULL;
static uint64_t g_runtime_generation = 1;
static uint32_t g_hot_threshold = 16;
static uint32_t g_loop_threshold = 2;
static int g_profile_only = 0;
static int g_telemetry_level = TELEMETRY_COUNTERS;

static PyObject *g_compile_callback = NULL;
static PyObject *g_profile_callback = NULL;
static PyObject *g_fallback_sentinel = NULL;

static int g_active_callbacks = 0;
static _Thread_local int tls_in_hook_callback = 0;

static __attribute__((noinline, cold)) int is_in_hook_callback_slow(void) {
    return tls_in_hook_callback;
}

static inline int in_hook_callback(void) {
    if (__builtin_expect(g_active_callbacks == 0, 1)) return 0;
    return is_in_hook_callback_slow();
}

static int g_dict_watcher_id = -1;
static int g_type_watcher_id = -1;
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

static inline size_t dict_ptr_hash(PyObject *d) {
    uint64_t x = (uint64_t)(uintptr_t)d;
    x = (x >> 4) * 11400714819323198485ULL;
    return (size_t)(x ^ (x >> 32));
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

static inline PicEntry *spec_pic_entry(SpecState *spec, int idx) {
    return (idx == 0) ? &spec->mono : &spec->poly[idx - 1];
}

static void close_library(PyObject *capsule) {
    void *ptr = PyCapsule_GetPointer(capsule, "zigaccel.library");
    if (ptr) dlclose(ptr);
}

/* Fast O(N_deps) C dependency vector check: zero PyDict_GetItem, zero tuple/type dispatch! */
static inline int entry_deps_valid(const PicEntry *ent) {
    uint16_t n = ent->dep_count;
    if (__builtin_expect(n == 0, 1)) return 1;
    const DepCheck *deps = ent->dep_vec;
    for (uint16_t i = 0; i < n; i++) {
        const DepCheck *d = &deps[i];
        if (d->kind == DEP_DICT_EPOCH) {
            if (__builtin_expect(d->u.d.epoch_ref->watch_failed ||
                                 d->u.d.epoch_ref->epoch != d->u.d.expected_epoch, 0)) {
                return 0;
            }
        } else if (d->kind == DEP_FUNC_CODE) {
            if (__builtin_expect(PyFunction_GET_CODE(d->u.obj.owner) != d->u.obj.expected, 0)) {
                return 0;
            }
        } else { /* DEP_CELL_VAL */
            if (__builtin_expect(PyCell_GET(d->u.obj.owner) != d->u.obj.expected, 0)) {
                return 0;
            }
        }
    }
    return 1;
}

static void clear_entry(PicEntry *entry) {
    if (entry->dep_vec) {
        for (uint16_t i = 0; i < entry->dep_count; i++) {
            if (entry->dep_vec[i].kind == DEP_DICT_EPOCH) {
                dict_epoch_decref(entry->dep_vec[i].u.d.epoch_ref);
            }
        }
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
    meta->flags = flags;
    meta->retries = 0;
}

static inline uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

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

static void code_extra_free(void *ptr) {
    if (!ptr || ptr == (void *)&g_ineligible_sentinel) return;
    CodeMeta *meta = (CodeMeta *)ptr;
    if (meta->spec) {
        free_spec_state(meta->spec);
    }
    free(meta);
}

/* Slow path for clearing frames with >8 locals or heap f_locals/frame_obj. */
static __attribute__((noinline, cold)) void clear_and_pop_frame_slow(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    int top = frame->stacktop;
    int need = (top > 0 ? top : 0) + 4;
    PyObject **refs = (PyObject **)malloc((size_t)need * sizeof(PyObject *));
    if (!refs) {
        for (int i = 0; i < top; i++) Py_CLEAR(frame->localsplus[i]);
        frame->stacktop = 0;
        Py_CLEAR(frame->f_funcobj);
        Py_CLEAR(frame->f_locals);
        Py_CLEAR(frame->frame_obj);
        Py_DECREF(frame->f_code);
        tstate->datastack_top = (PyObject **)frame;
        return;
    }
    int count = 0;
    for (int i = 0; i < top; i++) {
        PyObject *v = frame->localsplus[i];
        if (v != NULL) {
            refs[count++] = v;
            frame->localsplus[i] = NULL;
        }
    }
    frame->stacktop = 0;
    if (frame->f_funcobj) { refs[count++] = frame->f_funcobj; frame->f_funcobj = NULL; }
    if (frame->f_locals)  { refs[count++] = frame->f_locals;  frame->f_locals = NULL; }
    if (frame->frame_obj) { refs[count++] = (PyObject *)frame->frame_obj; frame->frame_obj = NULL; }
    PyObject *fcode = (PyObject *)frame->f_code;
    frame->f_code = NULL;
    if (fcode) refs[count++] = fcode;

    tstate->datastack_top = (PyObject **)frame;
    for (int i = 0; i < count; i++) {
        Py_DECREF(refs[i]);
    }
    free(refs);
}

/* Reentrant-destructor-safe frame pop: pops datastack_top BEFORE any Py_DECREF.
 * Outlined so za_eval_frame avoids stack-canary setup and loop unroll bloat. */
static __attribute__((noinline)) void clear_and_pop_frame(PyThreadState *tstate, _PyInterpreterFrame *frame) {
    int top = frame->stacktop;
    if (__builtin_expect(top > 12 || frame->f_locals != NULL || frame->frame_obj != NULL, 0)) {
        clear_and_pop_frame_slow(tstate, frame);
        return;
    }
    PyObject *refs[12];
    int count = 0;
    for (int i = 0; i < top; i++) {
        PyObject *v = frame->localsplus[i];
        if (v != NULL) {
            refs[count++] = v;
            frame->localsplus[i] = NULL;
        }
    }
    frame->stacktop = 0;
    PyObject *funcobj = frame->f_funcobj;
    PyObject *fcode = (PyObject *)frame->f_code;
    frame->f_funcobj = NULL;
    frame->f_code = NULL;

    /* Pop interpreter datastack BEFORE any destructor can push new frames! */
    tstate->datastack_top = (PyObject **)frame;

    for (int i = 0; i < count; i++) {
        Py_DECREF(refs[i]);
    }
    Py_XDECREF(funcobj);
    Py_XDECREF(fcode);
}

static inline int can_pop_frame_fast(PyThreadState *tstate, _PyInterpreterFrame *frame) {
    return frame->owner == FRAME_OWNED_BY_THREAD &&
           frame->frame_obj == NULL &&
           tstate->datastack_chunk != NULL &&
           ((PyObject **)frame > &tstate->datastack_chunk->data[0]) &&
           ((PyObject **)frame < tstate->datastack_top);
}

static int code_is_eligible_shape(PyCodeObject *code) {
    if (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE)) {
        return 0;
    }
    if (code->co_flags & (CO_VARARGS | CO_VARKEYWORDS)) {
        return 0;
    }
    if (code->co_argcount > 8 || code->co_kwonlyargcount != 0) {
        return 0;
    }
    if (code->co_name && PyUnicode_Check(code->co_name)) {
        Py_ssize_t len = 0;
        const char *nm = PyUnicode_AsUTF8AndSize(code->co_name, &len);
        if (nm && len > 0 && nm[0] == '<') {
            return 0;
        }
    }
    return 1;
}

/* Zero-allocation in-place bytecode scan using version-correct CPython 3.12 opcode.h constants. */
static int code_likely_has_loop(PyCodeObject *code) {
    Py_ssize_t n = Py_SIZE(code);
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    for (Py_ssize_t i = 0; i < n; i++) {
        uint8_t op = units[i].op.code;
        if (op == JUMP_BACKWARD || op == JUMP_BACKWARD_NO_INTERRUPT ||
            op == FOR_ITER || op == FOR_ITER_LIST || op == FOR_ITER_TUPLE ||
            op == FOR_ITER_RANGE || op == FOR_ITER_GEN ||
            op == INSTRUMENTED_JUMP_BACKWARD || op == INSTRUMENTED_FOR_ITER) {
            return 1;
        }
    }
    return 0;
}

static __attribute__((noinline)) int guards_valid_slow(const SpecState *spec, const _PyInterpreterFrame *frame) {
    uint8_t mask = spec->guard_mask;
    if ((mask & GUARD_BIT_GLOBALS) != 0) {
        const DictEpoch *ge = spec->globals_epoch;
        if (spec->expected_globals != frame->f_globals ||
            ge == NULL || ge->watch_failed ||
            ge->epoch != spec->expected_globals_ver) {
            return 0;
        }
    }
    if ((mask & GUARD_BIT_BUILTINS) != 0) {
        const DictEpoch *be = spec->builtins_epoch;
        if (spec->expected_builtins != frame->f_builtins ||
            be == NULL || be->watch_failed ||
            be->epoch != spec->expected_builtins_ver) {
            return 0;
        }
    }
    if ((mask & GUARD_BIT_TYPES) != 0) {
        if (spec->expected_types_ver != g_types_version) {
            return 0;
        }
    }
    if ((mask & GUARD_BIT_CLOSURE) != 0) {
        if (spec->expected_funcobj != frame->f_funcobj || !PyFunction_Check(frame->f_funcobj)) {
            return 0;
        }
        PyObject *closure = PyFunction_GetClosure(frame->f_funcobj);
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
    if (__builtin_expect(spec->guard_mask == 0, 1)) return 1;
    return guards_valid_slow(spec, frame);
}

/* Branch-minimal monitoring check: two 8-byte unaligned loads covering 15 monitor bytes. */
static inline int monitoring_active(PyThreadState *tstate, PyCodeObject *code) {
    const uint8_t *g = tstate->interp->monitors.tools;
    uint64_t lo, hi;
    memcpy(&lo, g, 8);
    memcpy(&hi, g + sizeof(tstate->interp->monitors.tools) - 8, 8);
    if (__builtin_expect((lo | hi) != 0, 0)) return 1;
    if (__builtin_expect(code->_co_monitoring != NULL, 0)) {
        const uint8_t *l = code->_co_monitoring->local_monitors.tools;
        uint64_t llo, lhi;
        memcpy(&llo, l, 8);
        memcpy(&lhi, l + sizeof(code->_co_monitoring->local_monitors.tools) - 8, 8);
        if ((llo | lhi) != 0) return 1;
    }
    return 0;
}

static PyObject *za_eval_frame(PyThreadState *tstate, _PyInterpreterFrame *frame, int throwflag);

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

/* O(1) representation-aware argument matcher (zero sequence scan!). */
static inline ZaGuardStatus pic_entry_match(
    const PicEntry *ent,
    PyObject *const *locals,
    int stacktop
) {
    int nargs = ent->nargs;
    if (__builtin_expect(nargs > 8 || stacktop < nargs, 0)) {
        return ZA_STATUS_FRAME_INELIGIBLE;
    }
    if (ent->check_arg_types) {
        int check_ek = ent->check_elem_kinds;
        for (int a = 0; a < nargs; a++) {
            PyObject *lv = locals[a];
            PyObject *gt = ent->guard_types[a];
            if (__builtin_expect(lv == NULL || (gt != NULL && (PyObject *)Py_TYPE(lv) != gt), 0)) {
                return ZA_STATUS_TYPE_MISMATCH;
            }
            if (__builtin_expect(check_ek && ent->elem_kinds[a] != ELEM_KIND_ANY, 0)) {
                uint8_t ek = ent->elem_kinds[a];
                PyObject *e0 = NULL;
                if (gt == (PyObject *)&PyList_Type) {
                    if (__builtin_expect(PyList_GET_SIZE(lv) == 0, 0)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    e0 = PyList_GET_ITEM(lv, 0);
                } else if (gt == (PyObject *)&PyTuple_Type) {
                    if (__builtin_expect(PyTuple_GET_SIZE(lv) == 0, 0)) {
                        return ZA_STATUS_REPR_MISMATCH;
                    }
                    e0 = PyTuple_GET_ITEM(lv, 0);
                }
                if (e0 != NULL) {
                    PyTypeObject *etp = Py_TYPE(e0);
                    if (ek == ELEM_KIND_INT) {
                        if (__builtin_expect(etp != &PyLong_Type, 0)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    } else if (ek == ELEM_KIND_FLOAT) {
                        if (__builtin_expect(etp != &PyFloat_Type, 0)) {
                            return ZA_STATUS_REPR_MISMATCH;
                        }
                    }
                }
            }
        }
    } else {
        for (int a = 0; a < nargs; a++) {
            if (__builtin_expect(locals[a] == NULL, 0)) {
                return ZA_STATUS_TYPE_MISMATCH;
            }
        }
    }
    if (__builtin_expect(ent->dep_count != 0 && !entry_deps_valid(ent), 0)) {
        return ZA_STATUS_DEP_INVALID;
    }
    return ZA_STATUS_OK;
}

/* Outlined cold compile trigger helper */
static __attribute__((noinline, cold)) PyObject *za_trigger_compile(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    uint8_t prev_state = meta->state;
    meta->state = STATE_COMPILING;
    g_total_compile_triggers++;
    g_active_callbacks++;
    tls_in_hook_callback = 1;

    int nargs = code->co_argcount;
    PyObject *args_tup = PyTuple_New(nargs);
    if (args_tup) {
        for (int i = 0; i < nargs; i++) {
            PyObject *v = frame->localsplus[i];
            if (!v) v = Py_None;
            Py_INCREF(v);
            PyTuple_SET_ITEM(args_tup, i, v);
        }
        PyObject *cb_res = PyObject_CallFunctionObjArgs(
            g_compile_callback,
            (PyObject *)code,
            args_tup,
            frame->f_globals ? frame->f_globals : Py_None,
            frame->f_builtins ? frame->f_builtins : Py_None,
            frame->f_funcobj ? frame->f_funcobj : Py_None,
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
static __attribute__((noinline, cold)) PyObject *za_eval_cold(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    if (meta == NULL) {
        if (!code_is_eligible_shape(code)) {
            if (PyUnstable_Code_SetExtra((PyObject *)code, g_extra_idx, &g_ineligible_sentinel) < 0) {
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
        if (PyUnstable_Code_SetExtra((PyObject *)code, g_extra_idx, meta) < 0) {
            PyErr_Clear();
            free(meta);
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    } else if (meta->generation != g_runtime_generation) {
        reset_code_meta(meta);
    }

    if (meta->state == STATE_BLACKLISTED) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }
    meta->call_count++;

    if (g_profile_only) {
        if (g_profile_callback != NULL && (meta->call_count == 1 || meta->call_count == g_hot_threshold)) {
            g_active_callbacks++;
            tls_in_hook_callback = 1;
            int nargs = code->co_argcount;
            PyObject *arg_types = PyTuple_New(nargs);
            if (arg_types) {
                for (int i = 0; i < nargs; i++) {
                    PyObject *v = frame->localsplus[i];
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
        if (meta->call_count >= g_loop_threshold && !(meta->flags & META_FLAG_LOOP_CHECKED)) {
            meta->flags |= META_FLAG_LOOP_CHECKED;
            if (code_likely_has_loop(code)) {
                meta->flags |= META_FLAG_HAS_LOOP;
            }
        }
        uint32_t thresh = (meta->flags & META_FLAG_HAS_LOOP) ? g_loop_threshold : g_hot_threshold;
        if (meta->call_count >= thresh) {
            if (meta->spec != NULL && meta->spec->rejected_sig_count > 0) {
                int nargs = code->co_argcount;
                if (frame->stacktop >= nargs) {
                    uint64_t sh = compute_sig_hash(frame->localsplus, nargs);
                    if (sig_is_rejected(meta->spec, sh)) {
                        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
                    }
                }
            }
            return za_trigger_compile(tstate, frame, throwflag, code, meta);
        }
    }

    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
}

/* Outlined polymorphic dispatch, guard-fail fallback, hot-entry promotion, and recompile */
static __attribute__((noinline, cold)) PyObject *za_eval_poly_or_miss(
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
        PyObject *const *locals = frame->localsplus;
        int stacktop = frame->stacktop;
        ZaGuardStatus best_status = mono_status;
        int matched_exact_entry = (mono_status == ZA_STATUS_VALUE_DEOPT);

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
            PyObject *library = (native_fn != NULL && ent->library != NULL) ? Py_NewRef(ent->library) : NULL;
            PyObject *callable = (native_fn == NULL && ent->py_callable != NULL) ? Py_NewRef(ent->py_callable) : NULL;

            if (native_fn != NULL) {
                res = native_fn(locals, ent->nargs, frame->f_globals, &guard_failed);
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
                clear_and_pop_frame(tstate, frame);
                return res;
            }
            if (PyErr_Occurred()) {
                g_total_exceptions++;
                clear_and_pop_frame(tstate, frame);
                return NULL;
            }
            best_status = ZA_STATUS_VALUE_DEOPT;
        }

        spec->guard_fails++;
        g_total_guard_fails++;
        if (best_status == ZA_STATUS_TYPE_MISMATCH) g_total_type_mismatches++;
        else if (best_status == ZA_STATUS_REPR_MISMATCH) g_total_repr_mismatches++;
        else if (best_status == ZA_STATUS_VALUE_DEOPT) g_total_value_deopts++;
        else if (best_status == ZA_STATUS_DEP_INVALID) g_total_dep_invalidations++;
        else if (best_status == ZA_STATUS_FRAME_INELIGIBLE) g_total_frame_ineligible++;

        /* Trigger specialization for novel type OR representation mismatch unless already rejected! */
        if (!matched_exact_entry &&
            (best_status == ZA_STATUS_TYPE_MISMATCH || best_status == ZA_STATUS_REPR_MISMATCH) &&
            spec->pic_count < MAX_PIC_ENTRIES &&
            g_compile_callback != NULL && !g_profile_only &&
            meta->retries < 16) {
            int nargs = code->co_argcount;
            if (stacktop >= nargs) {
                uint64_t sh = compute_sig_hash(locals, nargs);
                if (!sig_is_rejected(spec, sh)) {
                    return za_trigger_compile(tstate, frame, throwflag, code, meta);
                }
            }
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    spec->guard_fails++;
    g_total_guard_fails++;
    int fast_ok = can_pop_frame_fast(tstate, frame);
    if (!fast_ok) {
        g_total_frame_ineligible++;
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (!guards_valid(spec, frame)) {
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
    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
}

/* Dedicated monomorphic native dispatcher: keeps za_eval_frame razor-thin and
 * free of stack-canary / native-call register pressure on unsupported frames. */
static __attribute__((noinline)) PyObject *za_dispatch_mono(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
    if (g_telemetry_level >= TELEMETRY_COUNTERS) {
        g_total_eval_calls++;
    }

    SpecState *spec = meta->spec;
    if (__builtin_expect(!can_pop_frame_fast(tstate, frame) || !guards_valid(spec, frame), 0)) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 0, ZA_STATUS_DEP_INVALID, 0);
    }

    PicEntry *ent = &spec->mono;
    PyObject *const *locals = frame->localsplus;
    ZaGuardStatus mstatus = pic_entry_match(ent, locals, frame->stacktop);
    if (__builtin_expect(mstatus != ZA_STATUS_OK, 0)) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, mstatus, 1);
    }

    int nargs = ent->nargs;
    int do_time = (g_telemetry_level >= TELEMETRY_SAMPLED) &&
                  (g_telemetry_level == TELEMETRY_DETAILED || ((spec->hits & 63u) == 0));
    uint64_t t0 = __builtin_expect(do_time, 0) ? now_ns() : 0;
    PyObject *res = NULL;
    int guard_failed = 0;

    ZigNativeFn native_fn = ent->native_fn;
    if (__builtin_expect(native_fn != NULL, 1)) {
        PyObject *library = Py_NewRef(ent->library);
        res = native_fn(locals, nargs, frame->f_globals, &guard_failed);
        Py_DECREF(library);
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

    if (__builtin_expect(!guard_failed, 1)) {
        ent->entry_hits++;
        if (g_telemetry_level >= TELEMETRY_COUNTERS) {
            spec->hits++;
            g_total_native_hits++;
            if (__builtin_expect(do_time, 0)) {
                uint64_t dt = now_ns() - t0;
                spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
            }
        }
        clear_and_pop_frame(tstate, frame);
        return res;
    }
    if (__builtin_expect(PyErr_Occurred() != NULL, 0)) {
        g_total_exceptions++;
        clear_and_pop_frame(tstate, frame);
        return NULL;
    }
    return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, ZA_STATUS_VALUE_DEOPT, 1);
}

/* Razor-thin PEP 523 eval-frame gate: zero TLS PLT call, zero stack canary,
 * immediate tail-call to _PyEval_EvalFrameDefault on unsupported/blacklisted frames. */
static PyObject *za_eval_frame(PyThreadState *tstate, _PyInterpreterFrame *frame, int throwflag) {
    if (__builtin_expect(
            !g_hook_enabled || throwflag || in_hook_callback() ||
            tstate->c_tracefunc != NULL || tstate->c_profilefunc != NULL ||
            tstate->interp != g_installed_interp || frame->f_code == NULL, 0)) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    PyCodeObject *code = frame->f_code;
    if (__builtin_expect(monitoring_active(tstate, code), 0)) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    CodeMeta *meta = NULL;
    if (__builtin_expect(code->co_extra != NULL, 1)) {
        if (__builtin_expect(PyUnstable_Code_GetExtra((PyObject *)code, g_extra_idx, (void **)&meta) < 0, 0)) {
            PyErr_Clear();
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    }

    if (__builtin_expect(meta == &g_ineligible_sentinel, 0)) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (__builtin_expect(meta == NULL || meta->generation != g_runtime_generation, 0)) {
        return za_eval_cold(tstate, frame, throwflag, code, meta);
    }
    if (meta->state == STATE_BLACKLISTED) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }
    if (__builtin_expect(meta->state == STATE_SPECIALIZED, 1)) {
        return za_dispatch_mono(tstate, frame, throwflag, code, meta);
    }
    return za_eval_cold(tstate, frame, throwflag, code, meta);
}

/* =========================================================================
 * Python Management API
 * ========================================================================= */

static void ensure_watchers(void) {
    if (g_dict_watcher_id < 0) {
        g_dict_watcher_id = PyDict_AddWatcher(dict_watch_callback);
    }
    if (g_type_watcher_id < 0) {
        g_type_watcher_id = PyType_AddWatcher(type_watch_callback);
    }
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
                DictEpoch *ge = dict_table_get_or_create(globals_dict, 0);
                if (ge) {
                    for (Py_ssize_t i = 0; i < n; i++) {
                        dict_epoch_add_key(ge, PySequence_Fast_GET_ITEM(seq, i));
                    }
                    *out_globals_epoch = ge;
                }
                mask |= GUARD_BIT_GLOBALS;
            }
            Py_DECREF(seq);
        } else {
            PyErr_Clear();
        }
    }
    if (watch_builtins && PyDict_Check(builtins_dict)) {
        DictEpoch *be = dict_table_get_or_create(builtins_dict, 1);
        *out_builtins_epoch = be;
        mask |= GUARD_BIT_BUILTINS;
    }
    if (watched_types != NULL && watched_types != Py_None && g_type_watcher_id >= 0) {
        PyObject *seq = PySequence_Fast(watched_types, "watched_types must be a sequence");
        if (seq) {
            Py_ssize_t n = PySequence_Fast_GET_SIZE(seq);
            if (n > 0) {
                for (Py_ssize_t i = 0; i < n; i++) {
                    PyObject *t = PySequence_Fast_GET_ITEM(seq, i);
                    if (PyType_Check(t)) PyType_Watch(g_type_watcher_id, t);
                }
                mask |= GUARD_BIT_TYPES;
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
        g_extra_idx = PyUnstable_Eval_RequestCodeExtraIndex(code_extra_free);
        if (g_extra_idx < 0) return -1;
    }
    return 0;
}

static CodeMeta *ensure_meta_for_write(PyObject *code_obj) {
    CodeMeta *meta = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
    if (!meta || meta == &g_ineligible_sentinel) {
        meta = (CodeMeta *)calloc(1, sizeof(CodeMeta));
        if (!meta) {
            PyErr_NoMemory();
            return NULL;
        }
        meta->generation = g_runtime_generation;
        if (PyUnstable_Code_SetExtra(code_obj, g_extra_idx, meta) < 0) {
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
        if (v < 0 || v > 2) {
            PyErr_SetString(PyExc_ValueError, "elem_kinds values must be in 0..2");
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
        "telemetry_level", NULL
    };
    PyObject *compile_cb = Py_None;
    PyObject *profile_cb = Py_None;
    PyObject *fb_sentinel = Py_None;
    unsigned int hot_thresh = 16;
    unsigned int loop_thresh = 2;
    int profile_only = 0;
    int measure_time = 0;
    int telemetry_level = -1;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "|OOOIIppi", kwlist,
            &compile_cb, &profile_cb, &fb_sentinel,
            &hot_thresh, &loop_thresh, &profile_only, &measure_time, &telemetry_level)) {
        return NULL;
    }

    PyInterpreterState *interp = PyInterpreterState_Get();
    if (PyInterpreterState_GetID(interp) != 0) {
        PyErr_SetString(PyExc_RuntimeError, "_zigaccel_hook only supports the main interpreter (subinterpreters are not supported)");
        return NULL;
    }

    _PyFrameEvalFunction existing = _PyInterpreterState_GetEvalFrameFunc(interp);
    if (!g_hook_installed && existing != NULL &&
        existing != _PyEval_EvalFrameDefault && existing != za_eval_frame) {
        PyErr_SetString(PyExc_RuntimeError, "another PEP 523 eval-frame hook is already installed");
        return NULL;
    }

    if (g_extra_idx < 0) {
        g_extra_idx = PyUnstable_Eval_RequestCodeExtraIndex(code_extra_free);
        if (g_extra_idx < 0) return NULL;
    }
    ensure_watchers();

    Py_XDECREF(g_compile_callback);
    g_compile_callback = (compile_cb == Py_None) ? NULL : Py_NewRef(compile_cb);
    Py_XDECREF(g_profile_callback);
    g_profile_callback = (profile_cb == Py_None) ? NULL : Py_NewRef(profile_cb);
    Py_XDECREF(g_fallback_sentinel);
    g_fallback_sentinel = (fb_sentinel == Py_None) ? NULL : Py_NewRef(fb_sentinel);

    g_hot_threshold = hot_thresh;
    g_loop_threshold = loop_thresh;
    g_profile_only = profile_only;
    if (telemetry_level >= TELEMETRY_OFF && telemetry_level <= TELEMETRY_DETAILED) {
        g_telemetry_level = telemetry_level;
    } else {
        g_telemetry_level = measure_time ? TELEMETRY_DETAILED : TELEMETRY_COUNTERS;
    }
    g_installed_interp = interp;
    g_runtime_generation++;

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
    g_runtime_generation++;
    if (g_hook_installed) {
        PyInterpreterState *interp = PyInterpreterState_Get();
        if (_PyInterpreterState_GetEvalFrameFunc(interp) == za_eval_frame) {
            _PyInterpreterState_SetEvalFrameFunc(interp, NULL);
        }
        g_hook_installed = 0;
    }
    g_installed_interp = NULL;
    Py_CLEAR(g_compile_callback);
    Py_CLEAR(g_profile_callback);
    Py_CLEAR(g_fallback_sentinel);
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
    spec->expected_types_ver = g_types_version;
}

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

    void *handle = dlopen(so_path, RTLD_NOW | RTLD_LOCAL);
    if (!handle) {
        PyErr_Format(PyExc_RuntimeError, "dlopen(%s) failed: %s", so_path, dlerror());
        return NULL;
    }
    void *sym = dlsym(handle, sym_name);
    if (!sym) {
        const char *err = dlerror();
        dlclose(handle);
        PyErr_Format(PyExc_RuntimeError, "dlsym(%s) failed: %s", sym_name, err ? err : "unknown");
        return NULL;
    }
    PyObject *library = PyCapsule_New(handle, "zigaccel.library", close_library);
    if (!library) {
        dlclose(handle);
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
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
            free(dep_vec);
        }
        Py_DECREF(library);
        return NULL;
    }
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) {
            if (dep_vec) {
                for (uint16_t i = 0; i < dep_count; i++) {
                    if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
                }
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
            for (uint16_t i = 0; i < dep_count; i++) {
                if (dep_vec[i].kind == DEP_DICT_EPOCH) dict_epoch_decref(dep_vec[i].u.d.epoch_ref);
            }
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
    Py_RETURN_NONE;
}

static PyObject *py_attach_callable(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "callable", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "elem_kinds", NULL
    };
    PyObject *code_obj = NULL;
    PyObject *callable = NULL;
    PyObject *globals_dict = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *arg_types = Py_None;
    PyObject *watched_global_keys = Py_None;
    int watch_builtins = 0;
    PyObject *watched_types = Py_None;
    PyObject *elem_kinds_obj = Py_None;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!OOO|OOpOO", kwlist,
            &PyCode_Type, &code_obj, &callable,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types, &elem_kinds_obj)) {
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

    int nargs = ((PyCodeObject *)code_obj)->co_argcount;
    PicEntry *ent = find_or_alloc_pic_slot(spec, nargs, arg_types, parsed_ek, check_ek);
    if (!ent) return NULL;
    memset(ent, 0, sizeof(*ent));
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
    Py_RETURN_NONE;
}

static PyObject *py_attach_native_capsule(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "capsule", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "elem_kinds", NULL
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

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!OOO|OOpOO", kwlist,
            &PyCode_Type, &code_obj, &capsule,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types, &elem_kinds_obj)) {
        return NULL;
    }

    if (!PyCapsule_IsValid(capsule, "zigaccel.native_fn")) {
        PyErr_SetString(PyExc_TypeError, "capsule must be a valid 'zigaccel.native_fn' PyCapsule");
        return NULL;
    }
    void *fn = PyCapsule_GetPointer(capsule, "zigaccel.native_fn");
    if (!fn) return NULL;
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

    int nargs = ((PyCodeObject *)code_obj)->co_argcount;
    PicEntry *ent = find_or_alloc_pic_slot(spec, nargs, arg_types, parsed_ek, check_ek);
    if (!ent) return NULL;
    memset(ent, 0, sizeof(*ent));
    ent->native_fn = (ZigNativeFn)fn;
    ent->library = Py_NewRef(capsule);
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
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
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
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&meta) < 0) return NULL;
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

static PyObject *py_get_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:n, s:i, s:i}",
        "eval_calls", (unsigned long long)g_total_eval_calls,
        "native_hits", (unsigned long long)g_total_native_hits,
        "guard_fails", (unsigned long long)g_total_guard_fails,
        "invalidations", (unsigned long long)g_total_invalidations,
        "compile_triggers", (unsigned long long)g_total_compile_triggers,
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
    g_total_eval_calls = 0;
    g_total_native_hits = 0;
    g_total_guard_fails = 0;
    g_total_invalidations = 0;
    g_total_compile_triggers = 0;
    g_total_type_mismatches = 0;
    g_total_repr_mismatches = 0;
    g_total_value_deopts = 0;
    g_total_dep_invalidations = 0;
    g_total_frame_ineligible = 0;
    g_total_exceptions = 0;
    g_total_pic_promotions = 0;
    g_total_sig_rejections = 0;
    Py_RETURN_NONE;
}

static PyMethodDef hook_methods[] = {
    {"install", (PyCFunction)py_install, METH_VARARGS | METH_KEYWORDS, "Install PEP 523 eval-frame hook."},
    {"uninstall", py_uninstall, METH_NOARGS, "Uninstall PEP 523 eval-frame hook."},
    {"set_enabled", py_set_enabled, METH_O, "Enable or pause eval-frame hook."},
    {"attach_native", (PyCFunction)py_attach_native, METH_VARARGS | METH_KEYWORDS, "Attach compiled Zig native function."},
    {"attach_native_capsule", (PyCFunction)py_attach_native_capsule, METH_VARARGS | METH_KEYWORDS, "Attach direct C-ABI ZigNativeFn PyCapsule."},
    {"attach_callable", (PyCFunction)py_attach_callable, METH_VARARGS | METH_KEYWORDS, "Attach fast C callable."},
    {"reject_signature", py_reject_signature, METH_VARARGS, "Reject one observed argument signature without blacklisting code."},
    {"blacklist_code", py_blacklist_code, METH_O, "Mark code object as permanently ineligible."},
    {"reset_code", py_reset_code, METH_O, "Reset specialization metadata."},
    {"code_stats", py_code_stats, METH_O, "Return per-code-object telemetry."},
    {"meta_sizes", py_meta_sizes, METH_NOARGS, "Return C metadata structure sizes in bytes."},
    {"get_stats", py_get_stats, METH_NOARGS, "Return global eval-hook telemetry."},
    {"reset_stats", py_reset_stats, METH_NOARGS, "Reset global counters."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef hook_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_zigaccel_hook",
    .m_doc = "CPython 3.12 PEP 523 eval-frame hook, fine-grained watchers, and compact monomorphic/PIC dispatcher.",
    .m_size = -1,
    .m_methods = hook_methods,
};

PyMODINIT_FUNC PyInit__zigaccel_hook(void) {
    return PyModule_Create(&hook_module);
}
