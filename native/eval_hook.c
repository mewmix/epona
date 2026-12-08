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

typedef enum {
    STATE_COLD = 0,
    STATE_SPECIALIZED = 1,
    STATE_BLACKLISTED = 2,
    STATE_COMPILING = 3,
} CodeState;

/* Compact PIC entry */
typedef struct {
    ZigNativeFn native_fn;      /* Direct C-ABI function pointer from Zig .so */
    PyObject *library;          /* Capsule owns the dlopen handle */
    PyObject *dependencies;     /* Optional tuple of runtime dependency checks */
    PyObject *py_callable;      /* Optional precompiled C callable (Tier 1/2 kernel) */
    PyObject *guard_types[8];   /* Strong refs to exact argument PyTypeObject*s */
    uint8_t nargs;
    uint8_t check_arg_types;
} PicEntry;

/* Lazily allocated ONLY for code objects that actually specialize.
 * Inlines one monomorphic PicEntry; allocates poly[] only if pic_count > 1. */
typedef struct {
    uint8_t pic_count;
    uint8_t poly_cap;           /* Capacity of poly[] (entries 1..pic_count-1) */
    uint8_t guard_mask;         /* bit 0: globals, bit 1: builtins, bit 2: types, bit 3: closure */
    uint8_t closure_guard_count;
    PyObject *expected_globals;   /* Borrowed pointer */
    PyObject *expected_builtins;  /* Borrowed pointer */
    PyObject *expected_funcobj;   /* Borrowed pointer for closure cell guard */
    PyObject *expected_cell_vals[MAX_CLOSURE_GUARDS]; /* Borrowed expected cell contents */
    uint64_t expected_globals_ver;
    uint64_t expected_builtins_ver;
    uint64_t expected_types_ver;
    uint64_t hits;
    uint64_t guard_fails;
    uint64_t total_native_ns;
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
    SpecState *spec;            /* NULL for cold & rejected code! */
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
 * Global Hook State & Fine-Grained Event-Driven Watchers (CPython 3.12)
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
static PyObject *g_watched_global_keys = NULL; /* Python set of watched global names */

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
static PyObject *g_watched_builtins_dict = NULL;

/* Global telemetry counters */
static uint64_t g_total_eval_calls = 0;
static uint64_t g_total_native_hits = 0;
static uint64_t g_total_guard_fails = 0;
static uint64_t g_total_invalidations = 0;
static uint64_t g_total_compile_triggers = 0;

static inline PicEntry *spec_pic_entry(SpecState *spec, int idx) {
    return (idx == 0) ? &spec->mono : &spec->poly[idx - 1];
}

static void close_library(PyObject *capsule) {
    void *ptr = PyCapsule_GetPointer(capsule, "zigaccel.library");
    if (ptr) dlclose(ptr);
}

static int dependencies_valid(PyObject *dependencies) {
    if (!dependencies) return 1;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(dependencies); i++) {
        PyObject *item = PyTuple_GET_ITEM(dependencies, i);
        PyObject *owner = PyTuple_GET_ITEM(item, 0);
        PyObject *expected = PyTuple_GET_ITEM(item, 2);
        PyObject *value;
        if (PyFunction_Check(owner)) value = PyFunction_GET_CODE(owner);
        else if (PyCell_Check(owner)) value = PyCell_GET(owner);
        else value = PyDict_GetItem(owner, PyTuple_GET_ITEM(item, 1));
        if (value != expected) return 0;
    }
    return 1;
}

static void clear_entry(PicEntry *entry) {
    Py_CLEAR(entry->library);
    Py_CLEAR(entry->dependencies);
    Py_CLEAR(entry->py_callable);
    for (int j = 0; j < 8; j++) Py_CLEAR(entry->guard_types[j]);
    entry->native_fn = NULL;
    entry->nargs = 0;
    entry->check_arg_types = 0;
}

static void free_spec_state(SpecState *spec) {
    if (!spec) return;
    for (int i = 0; i < spec->pic_count; i++) {
        clear_entry(spec_pic_entry(spec, i));
    }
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

static int dict_watch_callback(PyDict_WatchEvent event, PyObject *dict, PyObject *key, PyObject *new_value) {
    (void)new_value;
    if (event != PyDict_EVENT_ADDED && event != PyDict_EVENT_MODIFIED &&
        event != PyDict_EVENT_DELETED && event != PyDict_EVENT_CLEARED &&
        event != PyDict_EVENT_CLONED && event != PyDict_EVENT_DEALLOCATED) {
        return 0;
    }
    if (dict == g_watched_builtins_dict) {
        g_builtins_version++;
        g_total_invalidations++;
        return 0;
    }
    if (event == PyDict_EVENT_CLEARED || event == PyDict_EVENT_CLONED ||
        event == PyDict_EVENT_DEALLOCATED || key == NULL) {
        g_globals_version++;
        g_total_invalidations++;
        return 0;
    }
    if (g_watched_global_keys != NULL && PySet_GET_SIZE(g_watched_global_keys) > 0) {
        int found = PySet_Contains(g_watched_global_keys, key);
        if (found > 0) {
            g_globals_version++;
            g_total_invalidations++;
        } else if (found < 0) {
            PyErr_Clear();
            g_globals_version++;
            g_total_invalidations++;
        }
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
        if (spec->expected_globals != frame->f_globals ||
            spec->expected_globals_ver != g_globals_version) {
            return 0;
        }
    }
    if ((mask & GUARD_BIT_BUILTINS) != 0) {
        if (spec->expected_builtins != frame->f_builtins ||
            spec->expected_builtins_ver != g_builtins_version) {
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

/* Outlined cold compile trigger helper */
static __attribute__((noinline, cold)) PyObject *za_trigger_compile(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta
) {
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
        meta->state = STATE_BLACKLISTED;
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
            return za_trigger_compile(tstate, frame, throwflag, code, meta);
        }
    }

    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
}

/* Outlined polymorphic dispatch, guard-fail fallback, and invalidation recompile */
static __attribute__((noinline, cold)) PyObject *za_eval_poly_or_miss(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame,
    int throwflag,
    PyCodeObject *code,
    CodeMeta *meta,
    SpecState *spec,
    int start_idx,
    int pic_type_matched_in,
    int env_valid
) {
    if (env_valid) {
        PyObject *const *locals = frame->localsplus;
        int stacktop = frame->stacktop;
        int pic_type_matched = pic_type_matched_in;
        for (int p = start_idx; p < spec->pic_count; p++) {
            PicEntry *ent = spec_pic_entry(spec, p);
            int nargs = ent->nargs;
            if (nargs > 8 || stacktop < nargs) continue;
            int ok = 1;
            if (ent->check_arg_types) {
                for (int a = 0; a < nargs; a++) {
                    PyObject *lv = locals[a];
                    if (lv == NULL || (ent->guard_types[a] != NULL &&
                                       (PyObject *)Py_TYPE(lv) != ent->guard_types[a])) {
                        ok = 0;
                        break;
                    }
                }
            } else {
                for (int a = 0; a < nargs; a++) {
                    if (locals[a] == NULL) { ok = 0; break; }
                }
            }
            if (!ok) continue;
            if (ent->dependencies != NULL && !dependencies_valid(ent->dependencies)) continue;
            pic_type_matched = 1;

            int do_time = (g_telemetry_level == TELEMETRY_DETAILED) ||
                          (g_telemetry_level == TELEMETRY_SAMPLED && ((spec->hits & 63u) == 0));
            uint64_t t0 = do_time ? now_ns() : 0;
            PyObject *res = NULL;
            int guard_failed = 0;

            ZigNativeFn native_fn = ent->native_fn;
            PyObject *library = (native_fn != NULL && ent->library != NULL) ? Py_NewRef(ent->library) : NULL;
            PyObject *callable = (native_fn == NULL && ent->py_callable != NULL) ? Py_NewRef(ent->py_callable) : NULL;

            if (native_fn != NULL) {
                res = native_fn(locals, nargs, frame->f_globals, &guard_failed);
                Py_XDECREF(library);
            } else if (callable != NULL) {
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

            if (!guard_failed) {
                if (g_telemetry_level >= TELEMETRY_COUNTERS) {
                    spec->hits++;
                    g_total_native_hits++;
                    if (do_time) {
                        uint64_t dt = now_ns() - t0;
                        spec->total_native_ns += (g_telemetry_level == TELEMETRY_SAMPLED) ? (dt << 6) : dt;
                    }
                }
                clear_and_pop_frame(tstate, frame);
                return res;
            }
            if (PyErr_Occurred()) {
                clear_and_pop_frame(tstate, frame);
                return NULL;
            }
        }
        spec->guard_fails++;
        g_total_guard_fails++;
        if (!pic_type_matched && spec->pic_count < MAX_PIC_ENTRIES &&
            g_compile_callback != NULL && !g_profile_only && spec->guard_fails <= 8) {
            return za_trigger_compile(tstate, frame, throwflag, code, meta);
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    spec->guard_fails++;
    g_total_guard_fails++;
    if (can_pop_frame_fast(tstate, frame) && !guards_valid(spec, frame) &&
        g_compile_callback != NULL && !g_profile_only && spec->guard_fails <= 16) {
        for (int i = 0; i < spec->pic_count; i++) {
            clear_entry(spec_pic_entry(spec, i));
        }
        spec->pic_count = 0;
        meta->state = STATE_COLD;
        meta->call_count = g_hot_threshold;
        return za_trigger_compile(tstate, frame, throwflag, code, meta);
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
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 0, 0, 0);
    }

    PicEntry *ent = &spec->mono;
    int nargs = ent->nargs;
    PyObject *const *locals = frame->localsplus;
    if (__builtin_expect(frame->stacktop < nargs, 0)) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, 0, 1);
    }
    if (ent->check_arg_types) {
        for (int a = 0; a < nargs; a++) {
            PyObject *lv = locals[a];
            if (__builtin_expect(lv == NULL || (ent->guard_types[a] != NULL &&
                                                (PyObject *)Py_TYPE(lv) != ent->guard_types[a]), 0)) {
                return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, 0, 1);
            }
        }
    } else {
        for (int a = 0; a < nargs; a++) {
            if (__builtin_expect(locals[a] == NULL, 0)) {
                return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, 0, 1);
            }
        }
    }
    if (__builtin_expect(ent->dependencies != NULL && !dependencies_valid(ent->dependencies), 0)) {
        return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, 0, 1);
    }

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
        clear_and_pop_frame(tstate, frame);
        return NULL;
    }
    return za_eval_poly_or_miss(tstate, frame, throwflag, code, meta, spec, 1, 1, 1);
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
    if (g_watched_global_keys == NULL) {
        g_watched_global_keys = PySet_New(NULL);
    }
}

static uint8_t register_guards(
    PyObject *globals_dict,
    PyObject *builtins_dict,
    PyObject *watched_global_keys,
    int watch_builtins,
    PyObject *watched_types
) {
    ensure_watchers();
    uint8_t mask = 0;

    if (watched_global_keys != NULL && watched_global_keys != Py_None) {
        PyObject *seq = PySequence_Fast(watched_global_keys, "watched_global_keys must be a sequence");
        if (seq) {
            Py_ssize_t n = PySequence_Fast_GET_SIZE(seq);
            if (n > 0) {
                for (Py_ssize_t i = 0; i < n; i++) {
                    PySet_Add(g_watched_global_keys, PySequence_Fast_GET_ITEM(seq, i));
                }
                if (PyDict_Check(globals_dict) && g_dict_watcher_id >= 0) {
                    PyDict_Watch(g_dict_watcher_id, globals_dict);
                }
                mask |= GUARD_BIT_GLOBALS;
            }
            Py_DECREF(seq);
        } else {
            PyErr_Clear();
        }
    }
    if (watch_builtins && PyDict_Check(builtins_dict) && g_dict_watcher_id >= 0) {
        g_watched_builtins_dict = builtins_dict;
        PyDict_Watch(g_dict_watcher_id, builtins_dict);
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

static PicEntry *alloc_pic_slot(SpecState *spec) {
    if (spec->pic_count == 0) {
        spec->pic_count = 1;
        return &spec->mono;
    }
    if (spec->pic_count >= MAX_PIC_ENTRIES) {
        PicEntry *ent = spec_pic_entry(spec, MAX_PIC_ENTRIES - 1);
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

static PyObject *py_attach_native(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "so_path", "sym_name", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types",
        "closure_func", "dependencies", NULL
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

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!ssOO|OOpOOO!", kwlist,
            &PyCode_Type, &code_obj, &so_path, &sym_name,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types,
            &closure_func, &PyTuple_Type, &dependencies)) {
        return NULL;
    }

    if (validate_attach_target((PyCodeObject *)code_obj, globals_dict, builtins_dict, arg_types) < 0) {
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

    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types);
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) {
        Py_DECREF(library);
        return NULL;
    }
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) {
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

    PicEntry *ent = alloc_pic_slot(spec);
    if (!ent) {
        Py_DECREF(library);
        return NULL;
    }
    memset(ent, 0, sizeof(*ent));
    ent->native_fn = (ZigNativeFn)sym;
    ent->library = library;
    ent->dependencies = dependencies && PyTuple_GET_SIZE(dependencies) ? Py_NewRef(dependencies) : NULL;
    ent->nargs = (uint8_t)((PyCodeObject *)code_obj)->co_argcount;
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    spec->guard_mask |= mask;
    spec->expected_globals = globals_dict;
    spec->expected_builtins = builtins_dict;
    spec->expected_globals_ver = g_globals_version;
    spec->expected_builtins_ver = g_builtins_version;
    spec->expected_types_ver = g_types_version;
    meta->state = STATE_SPECIALIZED;
    Py_RETURN_NONE;
}

static PyObject *py_attach_callable(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "code", "callable", "globals_dict", "builtins_dict",
        "arg_types", "watched_global_keys", "watch_builtins", "watched_types", NULL
    };
    PyObject *code_obj = NULL;
    PyObject *callable = NULL;
    PyObject *globals_dict = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *arg_types = Py_None;
    PyObject *watched_global_keys = Py_None;
    int watch_builtins = 0;
    PyObject *watched_types = Py_None;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "O!OOO|OOpO", kwlist,
            &PyCode_Type, &code_obj, &callable,
            &globals_dict, &builtins_dict,
            &arg_types, &watched_global_keys, &watch_builtins, &watched_types)) {
        return NULL;
    }

    if (!PyCallable_Check(callable)) {
        PyErr_SetString(PyExc_TypeError, "callable must be callable");
        return NULL;
    }
    if (validate_attach_target((PyCodeObject *)code_obj, globals_dict, builtins_dict, arg_types) < 0) {
        return NULL;
    }

    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types);
    CodeMeta *meta = ensure_meta_for_write(code_obj);
    if (!meta) return NULL;
    if (!meta->spec) {
        meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
        if (!meta->spec) return PyErr_NoMemory();
    }
    SpecState *spec = meta->spec;

    PicEntry *ent = alloc_pic_slot(spec);
    if (!ent) return NULL;
    memset(ent, 0, sizeof(*ent));
    ent->py_callable = Py_NewRef(callable);
    ent->nargs = (uint8_t)((PyCodeObject *)code_obj)->co_argcount;
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    spec->guard_mask |= mask;
    spec->expected_globals = globals_dict;
    spec->expected_builtins = builtins_dict;
    spec->expected_globals_ver = g_globals_version;
    spec->expected_builtins_ver = g_builtins_version;
    spec->expected_types_ver = g_types_version;
    meta->state = STATE_SPECIALIZED;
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
        "{s:I, s:I, s:I, s:K, s:K, s:K}",
        "call_count", meta->call_count,
        "state", (unsigned int)meta->state,
        "pic_count", (unsigned int)(spec ? spec->pic_count : 0),
        "hits", (unsigned long long)(spec ? spec->hits : 0),
        "guard_fails", (unsigned long long)(spec ? spec->guard_fails : 0),
        "total_native_ns", (unsigned long long)(spec ? spec->total_native_ns : 0)
    );
}

static PyObject *py_meta_sizes(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:n, s:n, s:n}",
        "code_meta_bytes", (Py_ssize_t)sizeof(CodeMeta),
        "spec_state_bytes", (Py_ssize_t)sizeof(SpecState),
        "pic_entry_bytes", (Py_ssize_t)sizeof(PicEntry)
    );
}

static PyObject *py_get_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:i, s:i}",
        "eval_calls", (unsigned long long)g_total_eval_calls,
        "native_hits", (unsigned long long)g_total_native_hits,
        "guard_fails", (unsigned long long)g_total_guard_fails,
        "invalidations", (unsigned long long)g_total_invalidations,
        "compile_triggers", (unsigned long long)g_total_compile_triggers,
        "globals_version", (unsigned long long)g_globals_version,
        "builtins_version", (unsigned long long)g_builtins_version,
        "types_version", (unsigned long long)g_types_version,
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
    Py_RETURN_NONE;
}

static PyMethodDef hook_methods[] = {
    {"install", (PyCFunction)py_install, METH_VARARGS | METH_KEYWORDS, "Install PEP 523 eval-frame hook."},
    {"uninstall", py_uninstall, METH_NOARGS, "Uninstall PEP 523 eval-frame hook."},
    {"set_enabled", py_set_enabled, METH_O, "Enable or pause eval-frame hook."},
    {"attach_native", (PyCFunction)py_attach_native, METH_VARARGS | METH_KEYWORDS, "Attach compiled Zig native function."},
    {"attach_callable", (PyCFunction)py_attach_callable, METH_VARARGS | METH_KEYWORDS, "Attach fast C callable."},
    {"blacklist_code", py_blacklist_code, METH_O, "Mark code object as ineligible."},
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
