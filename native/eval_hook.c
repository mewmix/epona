#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE
#include <Python.h>
#include <internal/pycore_frame.h>
#include <internal/pycore_interp.h>
#undef Py_BUILD_CORE

#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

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

typedef enum {
    STATE_COLD = 0,
    STATE_SPECIALIZED = 1,
    STATE_BLACKLISTED = 2,
    STATE_COMPILING = 3,
} CodeState;

typedef struct {
    ZigNativeFn native_fn;      /* Direct C-ABI function pointer from Zig .so */
    PyObject *library;          /* Capsule owns the dlopen handle. */
    PyObject *dependencies;
    PyObject *py_callable;      /* Optional precompiled C callable (Tier 1/2 kernel) */
    PyObject *guard_types[8];   /* Strong refs to exact argument PyTypeObject*s */
    int nargs;
    int check_arg_types;
} PicEntry;

#define MAX_CLOSURE_GUARDS 8

#ifdef Py_GIL_DISABLED
#error "_zigaccel_hook does not support free-threaded CPython builds yet"
#endif

typedef struct {
    uint64_t generation;
    uint32_t call_count;
    uint8_t state;
    uint8_t pic_count;
    uint8_t has_loop;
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
    PicEntry pic[MAX_PIC_ENTRIES];
} CodeExtra;

#define GUARD_BIT_GLOBALS  (1u << 0)
#define GUARD_BIT_BUILTINS (1u << 1)
#define GUARD_BIT_TYPES    (1u << 2)
#define GUARD_BIT_CLOSURE  (1u << 3)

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
static int g_measure_time = 0;

static PyObject *g_compile_callback = NULL;
static PyObject *g_profile_callback = NULL;
static PyObject *g_fallback_sentinel = NULL;
static PyObject *g_watched_global_keys = NULL; /* Python set of watched global names */

static _Thread_local int tls_in_hook_callback = 0;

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

static void reset_code_extra(CodeExtra *extra) {
    for (int i = 0; i < extra->pic_count; i++) {
        clear_entry(&extra->pic[i]);
    }
    uint8_t has_loop = extra->has_loop;
    memset(extra, 0, sizeof(*extra));
    extra->generation = g_runtime_generation;
    extra->has_loop = has_loop;
    extra->state = STATE_COLD;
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
    /* Fine-grained global key filtering: only invalidate when a watched global key changes
     * (or dict is cleared/cloned/deallocated). Unrelated module-level loop variables never thrash! */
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
    CodeExtra *ex = (CodeExtra *)ptr;
    if (!ex) return;
    for (int i = 0; i < ex->pic_count; i++) {
        clear_entry(&ex->pic[i]);
    }
    free(ex);
}

/* Reentrant-destructor-safe frame pop: extract all owned references and pop
 * tstate->datastack_top BEFORE running any Py_DECREF (which may invoke Python __del__). */
static inline void clear_and_pop_frame(PyThreadState *tstate, _PyInterpreterFrame *frame) {
    PyObject *stack_buf[24];
    int top = frame->stacktop;
    int cap = 24;
    PyObject **refs = stack_buf;
    int need = (top > 0 ? top : 0) + 4;
    if (need > cap) {
        refs = (PyObject **)malloc((size_t)need * sizeof(PyObject *));
        if (!refs) {
            /* OOM fallback: pop carefully in place */
            for (int i = 0; i < top; i++) Py_CLEAR(frame->localsplus[i]);
            frame->stacktop = 0;
            Py_CLEAR(frame->f_funcobj);
            Py_CLEAR(frame->f_locals);
            Py_CLEAR(frame->frame_obj);
            Py_DECREF(frame->f_code);
            tstate->datastack_top = (PyObject **)frame;
            return;
        }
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

    /* Pop interpreter datastack BEFORE any destructor can push new frames! */
    tstate->datastack_top = (PyObject **)frame;

    for (int i = 0; i < count; i++) {
        Py_DECREF(refs[i]);
    }
    if (refs != stack_buf) {
        free(refs);
    }
}

static inline int can_pop_frame_fast(PyThreadState *tstate, _PyInterpreterFrame *frame) {
    if (frame->owner != FRAME_OWNED_BY_THREAD) return 0;
    if (frame->frame_obj != NULL) return 0;
    if (tstate->datastack_chunk == NULL) return 0;
    return ((PyObject **)frame > &tstate->datastack_chunk->data[0]) &&
           ((PyObject **)frame < tstate->datastack_top);
}

static inline int code_is_eligible_shape(PyCodeObject *code) {
    if (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE)) {
        return 0;
    }
    if (code->co_flags & (CO_VARARGS | CO_VARKEYWORDS)) {
        return 0;
    }
    if (code->co_argcount > 8) {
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

static inline int code_likely_has_loop(PyCodeObject *code) {
    PyObject *co_code = PyCode_GetCode(code);
    if (!co_code) {
        PyErr_Clear();
        return 0;
    }
    Py_ssize_t n = PyBytes_GET_SIZE(co_code);
    const unsigned char *b = (const unsigned char *)PyBytes_AS_STRING(co_code);
    int has_loop = 0;
    /* CPython 3.12: JUMP_BACKWARD=140, FOR_ITER=93 */
    for (Py_ssize_t i = 0; i + 1 < n; i += 2) {
        if (b[i] == 140 || b[i] == 93) {
            has_loop = 1;
            break;
        }
    }
    Py_DECREF(co_code);
    return has_loop;
}

static inline int guards_valid(const CodeExtra *extra, const _PyInterpreterFrame *frame) {
    if ((extra->guard_mask & GUARD_BIT_GLOBALS) != 0) {
        if (extra->expected_globals != frame->f_globals ||
            extra->expected_globals_ver != g_globals_version) {
            return 0;
        }
    }
    if ((extra->guard_mask & GUARD_BIT_BUILTINS) != 0) {
        if (extra->expected_builtins != frame->f_builtins ||
            extra->expected_builtins_ver != g_builtins_version) {
            return 0;
        }
    }
    if ((extra->guard_mask & GUARD_BIT_TYPES) != 0) {
        if (extra->expected_types_ver != g_types_version) {
            return 0;
        }
    }
    if ((extra->guard_mask & GUARD_BIT_CLOSURE) != 0) {
        if (extra->expected_funcobj != frame->f_funcobj || !PyFunction_Check(frame->f_funcobj)) {
            return 0;
        }
        PyObject *closure = PyFunction_GetClosure(frame->f_funcobj);
        if (!closure || !PyTuple_Check(closure) ||
            PyTuple_GET_SIZE(closure) < extra->closure_guard_count) {
            return 0;
        }
        for (int i = 0; i < extra->closure_guard_count; i++) {
            PyObject *cell = PyTuple_GET_ITEM(closure, i);
            if (!PyCell_Check(cell) || PyCell_GET(cell) != extra->expected_cell_vals[i]) {
                return 0;
            }
        }
    }
    return 1;
}

static inline int monitoring_active(PyThreadState *tstate, PyCodeObject *code) {
    static const _Py_GlobalMonitors disabled_global = {0};
    static const _Py_LocalMonitors disabled_local = {0};
    return memcmp(&tstate->interp->monitors, &disabled_global, sizeof(disabled_global)) ||
        (code->_co_monitoring && memcmp(&code->_co_monitoring->local_monitors,
                                        &disabled_local, sizeof(disabled_local)));
}

static PyObject *za_eval_frame(PyThreadState *tstate, _PyInterpreterFrame *frame, int throwflag) {
    if (!g_hook_enabled || throwflag || tls_in_hook_callback || frame->f_code == NULL ||
        tstate->interp != g_installed_interp ||
        tstate->c_tracefunc || tstate->c_profilefunc || monitoring_active(tstate, frame->f_code)) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    PyCodeObject *code = frame->f_code;
    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra((PyObject *)code, g_extra_idx, (void **)&extra) < 0) {
        PyErr_Clear();
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    if (extra != NULL && extra->generation != g_runtime_generation) {
        reset_code_extra(extra);
    }

    if (extra != NULL && extra->state == STATE_BLACKLISTED) {
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    g_total_eval_calls++;

    /* Fast path: specialized native function! */
    if (extra != NULL && extra->state == STATE_SPECIALIZED) {
        if (can_pop_frame_fast(tstate, frame) && guards_valid(extra, frame)) {
            PyObject *const *locals = frame->localsplus;
            int stacktop = frame->stacktop;
            int pic_type_matched = 0;
            for (int p = 0; p < extra->pic_count; p++) {
                PicEntry *ent = &extra->pic[p];
                int nargs = ent->nargs;
                if (nargs < 0 || nargs > 8 || stacktop < nargs) continue;
                int has_null = 0;
                for (int a = 0; a < nargs; a++) {
                    if (locals[a] == NULL) {
                        has_null = 1;
                        break;
                    }
                }
                if (has_null) continue;
                if (ent->check_arg_types) {
                    int match = 1;
                    for (int a = 0; a < nargs; a++) {
                        if (ent->guard_types[a] != NULL &&
                            (PyObject *)Py_TYPE(locals[a]) != ent->guard_types[a]) {
                            match = 0;
                            break;
                        }
                    }
                    if (!match) continue;
                }
                if (!dependencies_valid(ent->dependencies)) continue;
                pic_type_matched = 1;

                uint64_t t0 = g_measure_time ? now_ns() : 0;
                PyObject *res = NULL;
                int guard_failed = 0;

                /* Snapshot entry fields locally before invoking native/callable (safe against concurrent invalidation). */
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
                    extra->hits++;
                    g_total_native_hits++;
                    if (g_measure_time) {
                        extra->total_native_ns += (now_ns() - t0);
                    }
                    clear_and_pop_frame(tstate, frame);
                    return res;
                }
                if (PyErr_Occurred()) {
                    clear_and_pop_frame(tstate, frame);
                    return NULL;
                }
            }
            /* All PIC entries missed or deopted cleanly before side effects */
            extra->guard_fails++;
            g_total_guard_fails++;
            if (!pic_type_matched && extra->pic_count < MAX_PIC_ENTRIES &&
                g_compile_callback != NULL && !g_profile_only && extra->guard_fails <= 8) {
                goto trigger_compile;
            }
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        } else {
            /* Version guard invalidated (watched global/builtin/type mutated!) */
            extra->guard_fails++;
            g_total_guard_fails++;
            if (g_compile_callback != NULL && !g_profile_only && extra->guard_fails <= 16) {
                /* Clear stale PIC entries before recompiling */
                for (int i = 0; i < extra->pic_count; i++) {
                    clear_entry(&extra->pic[i]);
                }
                extra->pic_count = 0;
                extra->state = STATE_COLD;
                extra->call_count = g_hot_threshold;
                goto trigger_compile;
            }
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    }

    if (extra == NULL) {
        if (!code_is_eligible_shape(code)) {
            CodeExtra *bl = (CodeExtra *)calloc(1, sizeof(CodeExtra));
            if (bl) {
                bl->generation = g_runtime_generation;
                bl->state = STATE_BLACKLISTED;
                if (PyUnstable_Code_SetExtra((PyObject *)code, g_extra_idx, bl) < 0) {
                    PyErr_Clear();
                    free(bl);
                }
            }
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
        extra = (CodeExtra *)calloc(1, sizeof(CodeExtra));
        if (!extra) {
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
        extra->generation = g_runtime_generation;
        extra->state = STATE_COLD;
        extra->has_loop = (uint8_t)code_likely_has_loop(code);
        if (PyUnstable_Code_SetExtra((PyObject *)code, g_extra_idx, extra) < 0) {
            PyErr_Clear();
            free(extra);
            return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
        }
    }

    extra->call_count++;

    if (g_profile_only) {
        if (g_profile_callback != NULL && (extra->call_count == 1 || extra->call_count == g_hot_threshold)) {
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
        }
        return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
    }

    uint32_t thresh = extra->has_loop ? g_loop_threshold : g_hot_threshold;
    if (extra->state == STATE_COLD && extra->call_count >= thresh && g_compile_callback != NULL) {
trigger_compile:
        extra->state = STATE_COMPILING;
        g_total_compile_triggers++;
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
        if (extra->state == STATE_COMPILING) {
            extra->state = STATE_BLACKLISTED;
        }
        if (extra->state == STATE_SPECIALIZED) {
            return za_eval_frame(tstate, frame, throwflag);
        }
    }

    return _PyEval_EvalFrameDefault(tstate, frame, throwflag);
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

static PyObject *py_install(PyObject *self, PyObject *args, PyObject *kwargs) {
    (void)self;
    static char *kwlist[] = {
        "compile_callback", "profile_callback", "fallback_sentinel",
        "hot_threshold", "loop_threshold", "profile_only", "measure_time", NULL
    };
    PyObject *compile_cb = Py_None;
    PyObject *profile_cb = Py_None;
    PyObject *fb_sentinel = Py_None;
    unsigned int hot_thresh = 16;
    unsigned int loop_thresh = 2;
    int profile_only = 0;
    int measure_time = 0;

    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "|OOOIIpp", kwlist,
            &compile_cb, &profile_cb, &fb_sentinel,
            &hot_thresh, &loop_thresh, &profile_only, &measure_time)) {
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
    g_measure_time = measure_time;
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
    uint8_t mask = register_guards(globals_dict, builtins_dict, watched_global_keys, watch_builtins, watched_types);

    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&extra) < 0) return NULL;
    if (!extra) {
        extra = (CodeExtra *)calloc(1, sizeof(CodeExtra));
        if (!extra) return PyErr_NoMemory();
        extra->generation = g_runtime_generation;
        if (PyUnstable_Code_SetExtra(code_obj, g_extra_idx, extra) < 0) {
            free(extra);
            return NULL;
        }
    } else if (extra->generation != g_runtime_generation) {
        reset_code_extra(extra);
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

    if (closure_func != Py_None && PyFunction_Check(closure_func)) {
        PyObject *closure = PyFunction_GetClosure(closure_func);
        if (closure && PyTuple_Check(closure)) {
            Py_ssize_t nc = PyTuple_GET_SIZE(closure);
            if (nc > 0 && nc <= MAX_CLOSURE_GUARDS) {
                extra->expected_funcobj = closure_func;
                extra->closure_guard_count = (uint8_t)nc;
                for (Py_ssize_t i = 0; i < nc; i++) {
                    PyObject *cell = PyTuple_GET_ITEM(closure, i);
                    extra->expected_cell_vals[i] = PyCell_Check(cell) ? PyCell_GET(cell) : NULL;
                }
                mask |= GUARD_BIT_CLOSURE;
            }
        }
    }

    int slot = extra->pic_count;
    if (slot >= MAX_PIC_ENTRIES) {
        slot = MAX_PIC_ENTRIES - 1;
        clear_entry(&extra->pic[slot]);
    } else {
        extra->pic_count++;
    }

    PicEntry *ent = &extra->pic[slot];
    memset(ent, 0, sizeof(*ent));
    ent->native_fn = (ZigNativeFn)sym;
    ent->library = library;
    ent->dependencies = dependencies && PyTuple_GET_SIZE(dependencies) ? Py_NewRef(dependencies) : NULL;
    ent->nargs = ((PyCodeObject *)code_obj)->co_argcount;
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    extra->guard_mask |= mask;
    extra->expected_globals = globals_dict;
    extra->expected_builtins = builtins_dict;
    extra->expected_globals_ver = g_globals_version;
    extra->expected_builtins_ver = g_builtins_version;
    extra->expected_types_ver = g_types_version;
    extra->state = STATE_SPECIALIZED;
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

    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&extra) < 0) return NULL;
    if (!extra) {
        extra = (CodeExtra *)calloc(1, sizeof(CodeExtra));
        if (!extra) return PyErr_NoMemory();
        extra->generation = g_runtime_generation;
        if (PyUnstable_Code_SetExtra(code_obj, g_extra_idx, extra) < 0) {
            free(extra);
            return NULL;
        }
    } else if (extra->generation != g_runtime_generation) {
        reset_code_extra(extra);
    }

    int slot = extra->pic_count;
    if (slot >= MAX_PIC_ENTRIES) {
        slot = MAX_PIC_ENTRIES - 1;
        clear_entry(&extra->pic[slot]);
    } else {
        extra->pic_count++;
    }

    PicEntry *ent = &extra->pic[slot];
    memset(ent, 0, sizeof(*ent));
    ent->py_callable = Py_NewRef(callable);
    ent->nargs = ((PyCodeObject *)code_obj)->co_argcount;
    if (arg_types != Py_None && PyTuple_Check(arg_types)) {
        Py_ssize_t nt = PyTuple_GET_SIZE(arg_types);
        ent->check_arg_types = 1;
        for (Py_ssize_t i = 0; i < nt && i < 8; i++) {
            PyObject *t = PyTuple_GET_ITEM(arg_types, i);
            ent->guard_types[i] = (t == Py_None) ? NULL : Py_NewRef(t);
        }
    }

    extra->guard_mask |= mask;
    extra->expected_globals = globals_dict;
    extra->expected_builtins = builtins_dict;
    extra->expected_globals_ver = g_globals_version;
    extra->expected_builtins_ver = g_builtins_version;
    extra->expected_types_ver = g_types_version;
    extra->state = STATE_SPECIALIZED;
    Py_RETURN_NONE;
}

static PyObject *py_blacklist_code(PyObject *self, PyObject *code_obj) {
    (void)self;
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&extra) < 0) return NULL;
    if (!extra) {
        extra = (CodeExtra *)calloc(1, sizeof(CodeExtra));
        if (!extra) return PyErr_NoMemory();
        extra->generation = g_runtime_generation;
        if (PyUnstable_Code_SetExtra(code_obj, g_extra_idx, extra) < 0) {
            free(extra);
            return NULL;
        }
    } else if (extra->generation != g_runtime_generation) {
        reset_code_extra(extra);
    }
    extra->state = STATE_BLACKLISTED;
    Py_RETURN_NONE;
}

static PyObject *py_reset_code(PyObject *self, PyObject *code_obj) {
    (void)self;
    if (!PyCode_Check(code_obj)) {
        PyErr_SetString(PyExc_TypeError, "expected code object");
        return NULL;
    }
    if (g_extra_idx < 0) Py_RETURN_NONE;
    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&extra) < 0) return NULL;
    if (extra) {
        reset_code_extra(extra);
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
    CodeExtra *extra = NULL;
    if (PyUnstable_Code_GetExtra(code_obj, g_extra_idx, (void **)&extra) < 0) return NULL;
    if (!extra) Py_RETURN_NONE;
    return Py_BuildValue(
        "{s:I, s:I, s:I, s:K, s:K, s:K}",
        "call_count", extra->call_count,
        "state", (unsigned int)extra->state,
        "pic_count", (unsigned int)extra->pic_count,
        "hits", (unsigned long long)extra->hits,
        "guard_fails", (unsigned long long)extra->guard_fails,
        "total_native_ns", (unsigned long long)extra->total_native_ns
    );
}

static PyObject *py_get_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue(
        "{s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:K, s:i}",
        "eval_calls", (unsigned long long)g_total_eval_calls,
        "native_hits", (unsigned long long)g_total_native_hits,
        "guard_fails", (unsigned long long)g_total_guard_fails,
        "invalidations", (unsigned long long)g_total_invalidations,
        "compile_triggers", (unsigned long long)g_total_compile_triggers,
        "globals_version", (unsigned long long)g_globals_version,
        "builtins_version", (unsigned long long)g_builtins_version,
        "types_version", (unsigned long long)g_types_version,
        "enabled", g_hook_enabled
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
    {"get_stats", py_get_stats, METH_NOARGS, "Return global eval-hook telemetry."},
    {"reset_stats", py_reset_stats, METH_NOARGS, "Reset global counters."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef hook_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_zigaccel_hook",
    .m_doc = "CPython 3.12 PEP 523 eval-frame hook, fine-grained watchers, and PIC dispatcher.",
    .m_size = -1,
    .m_methods = hook_methods,
};

PyMODINIT_FUNC PyInit__zigaccel_hook(void) {
    return PyModule_Create(&hook_module);
}
