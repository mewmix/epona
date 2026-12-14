/* Guarded Object-Method Register VM for CPython 3.12.
 *
 * Accelerates general object-oriented Python functions and methods:
 * - Guarded slot and shared-dict attribute loads and stores (4-entry MTF PIC,
 *   monomorphic-first tp_version_tag check, identity-preserving values)
 * - Fused global+class-const loads (`OVM_LOAD_GLOBAL_ATTR`) with zero refcount traffic
 * - Guarded speculative method inlining (`OVM_GUARD_METHOD`) supporting polymorphic
 *   inherited-method guards (4-entry MTF) with exact fallback to `OVM_CALL_METHOD`
 * - Polymorphic method call sites (4-entry MTF PIC) with epoch-guarded direct
 *   C-to-C unboxed VM dispatch (`ovm_exec_val`) and inline 1-attr getters
 * - Guarded constructor fast paths (`tp_alloc` + compiled `__init__`, list subclasses)
 * - Unboxed i64/f64/bool fast paths + direct C libm math.* calls
 * - Fast list/list-subclass/tuple/range iteration without iterator allocation
 * - Slim computed-goto core with outlined cold paths (low register pressure)
 */
#ifndef EPONA_OBJECT_VM_H
#define EPONA_OBJECT_VM_H

#if EPONA_PY_312

#include <math.h>
#include <limits.h>

#define OVM_MAX_REGS          64
#define OVM_MAX_ITERS          4
#define OVM_MAX_OPS          512
#define OVM_MAX_CONSTS        96
#define OVM_MAX_NAMES         64
#define OVM_MAX_GLOBALS       32
#define OVM_MAX_ATTR_ICS      64
#define OVM_MAX_STORE_ICS     48
#define OVM_MAX_METHOD_ICS    48
#define OVM_MAX_CALL_ICS      32
#define OVM_MAX_INLINE_GUARDS 24
#define OVM_PIC_WIDTH          4
#define OVM_MAX_DEPTH         48
#define OVM_REG_STACK_CAP   4096

/* Tag layout:
 *   OV_OBJ      (0) -> Owned PyObject* (must Py_DECREF on overwrite/exit)
 *   OV_BORROWED (1) -> Borrowed PyObject* (immortal or caller/plan-pinned; no DECREF)
 *   OV_F64      (2) -> Unboxed IEEE-754 double
 *   OV_I64      (3) -> Unboxed int64_t
 *   OV_BOOL     (4) -> Unboxed 0/1 boolean
 *   OV_NONE     (5) -> Unbound register
 */
enum {
    OV_OBJ      = 0,
    OV_BORROWED = 1,
    OV_F64      = 2,
    OV_I64      = 3,
    OV_BOOL     = 4,
    OV_NONE     = 5,
};

#define OV_IS_OBJ(v) ((v).tag <= OV_BORROWED)

typedef struct {
    uint64_t bits;
    uint8_t tag;
} ObjVal;

enum {
    OVM_LOAD_CONST          = 1,
    OVM_LOAD_GLOBAL         = 2,
    OVM_MOV                 = 3,
    OVM_LOAD_ATTR           = 4,
    OVM_STORE_ATTR          = 5,
    OVM_SUBSCR_GET          = 6,
    OVM_SUBSCR_SET          = 7,
    OVM_BINOP               = 8,
    OVM_UNARY               = 9,
    OVM_CMP                 = 10,
    OVM_JMP                 = 11,
    OVM_JMP_FALSE           = 12,
    OVM_JMP_TRUE            = 13,
    OVM_JMP_NONE            = 14,
    OVM_JMP_NOT_NONE        = 15,
    OVM_CALL_METHOD         = 16,
    OVM_CALL_FUNC           = 17,
    OVM_FOR_INIT            = 18,
    OVM_FOR_NEXT            = 19,
    OVM_BUILD_LIST          = 20,
    OVM_BUILD_TUPLE         = 21,
    OVM_SLICE               = 22,
    OVM_RETURN              = 23,
    OVM_RAISE_ASSERT        = 24,
    OVM_RAISE               = 25,
    OVM_UNPACK              = 26,
    OVM_STORE_GLOBAL        = 27,
    OVM_BUILD_MAP           = 28,
    OVM_MAP_ADD             = 29,
    OVM_LIST_APPEND         = 30,
    OVM_BUILD_CONST_KEY_MAP = 31,
    OVM_LOAD_GLOBAL_ATTR    = 32,
    OVM_GUARD_METHOD        = 33,
    OVM_LOAD_DEREF          = 34,
};

/* Binary subops */
enum {
    OVM_ADD = 0, OVM_SUB = 1, OVM_MUL = 2, OVM_DIV = 3,
    OVM_FLOORDIV = 4, OVM_MOD = 5, OVM_AND = 6, OVM_OR = 7,
    OVM_XOR = 8, OVM_LSHIFT = 9, OVM_RSHIFT = 10, OVM_POW = 11,
};

/* Unary subops */
enum {
    OVM_NOT = 0, OVM_NEG = 1, OVM_POS = 2, OVM_INVERT = 3, OVM_TO_BOOL = 4,
};

/* Compare subops */
enum {
    OVM_LT = 0, OVM_LE = 1, OVM_EQ = 2, OVM_NE = 3, OVM_GT = 4, OVM_GE = 5,
    OVM_IS = 6, OVM_IS_NOT = 7, OVM_IN = 8, OVM_NOT_IN = 9,
};

typedef struct {
    uint8_t op;
    uint8_t dst;
    uint8_t a;
    uint8_t b;
    uint16_t aux;
    uint16_t extra;
} ObjOp;

enum {
    OVM_ATTR_EMPTY      = 0,
    OVM_ATTR_SLOT       = 1,
    OVM_ATTR_SHARED     = 2,
    OVM_ATTR_TYPE_CONST = 3,
};

typedef struct {
    PyObject *type_wr;
    PyObject *type_ptr;  /* Validated against globals_cache or type_wr */
    const PyDictKeysObject *shared_keys;
    PyObject *const_val; /* Borrowed from guarded type dict while version matches */
    ObjVal const_ov;     /* Pre-unboxed scalar/None for zero-check OVM_LOAD_GLOBAL_ATTR */
    Py_ssize_t index;
    Py_ssize_t offset;
    unsigned int version;
    uint8_t kind;
    uint8_t const_unboxed;
} OvmAttrEntry;

typedef struct {
    OvmAttrEntry entries[OVM_PIC_WIDTH];
    uint8_t count;
} OvmAttrIC;

enum {
    OVM_METH_EMPTY       = 0,
    OVM_METH_PY_PLAN     = 1,
    OVM_METH_LIST_APP    = 2,
    OVM_METH_LIST_POP    = 3,
    OVM_METH_STATIC_PLAN = 4,
    OVM_METH_CLASS_PLAN  = 5,
    OVM_METH_PY_FALLBACK = 6,
    OVM_METH_CMETH_DESCR = 7,
    OVM_METH_DICT_GET    = 8,
};

struct ObjPlan;

typedef struct {
    PyObject *type_wr;
    PyObject *func_wr;
    PyObject *code_wr;
    PyObject *func_ptr;
    PyCodeObject *cached_code;
    struct ObjPlan *cached_plan; /* Borrowed; valid iff cached_epoch == g_ovm_plan_epoch */
    PyObject *cached_cap;        /* Borrowed capsule; Py_NewRef pinned during call */
    PyObject *cached_globals;
    PyObject *cached_builtins;
    uint64_t cached_epoch;
    const PyDictKeysObject *method_keys;
    Py_ssize_t dk_entries;
    Py_ssize_t shadow_index;
    Py_ssize_t dict_offset;
    unsigned int version;
    uint8_t kind;
    uint8_t dict_mode; /* 0=no_dict, 1=shared_values, 2=managed_dict, 3=offset_dict */
    uint8_t tried_compile;
} OvmMethodEntry;

typedef struct {
    OvmMethodEntry entries[OVM_PIC_WIDTH];
    uint8_t count;
} OvmMethodIC;

/* Polymorphic guard entry for speculatively inlined methods.
 * Multiple subclasses inheriting the exact same method share one inlined body! */
typedef struct {
    PyObject *type_wr;
    const PyDictKeysObject *method_keys;
    Py_ssize_t dk_entries;
    Py_ssize_t shadow_index;
    Py_ssize_t dict_offset;
    unsigned int version;
    uint8_t dict_mode;
} OvmInlineTypeEntry;

typedef struct {
    OvmInlineTypeEntry entries[OVM_PIC_WIDTH];
    PyObject *func_wr;
    PyObject *code_wr;
    PyObject *func_ptr;
    PyCodeObject *code_ptr;
    PyObject *name; /* Owned exact str ref */
    uint8_t count;
} OvmInlineGuard;

enum {
    OVM_CALL_EMPTY      = 0,
    OVM_CALL_ISINSTANCE = 1,
    OVM_CALL_LEN        = 2,
    OVM_CALL_MATH_SIN   = 3,
    OVM_CALL_MATH_COS   = 4,
    OVM_CALL_MATH_SQRT  = 5,
    OVM_CALL_MATH_FABS  = 6,
    OVM_CALL_PY_FUNC    = 7,
    OVM_CALL_TYPE_INIT  = 8,
    OVM_CALL_LIST_SUB0  = 9,
    OVM_CALL_BOOL       = 10,
    OVM_CALL_INT        = 11,
};

typedef struct {
    PyObject *target_wr;
    PyObject *target_ptr;
    PyObject *init_fn_wr;
    PyObject *init_fn_ptr;
    PyObject *code_wr;
    PyCodeObject *cached_code;
    struct ObjPlan *cached_plan;
    PyObject *cached_cap;
    PyObject *cached_globals;
    PyObject *cached_builtins;
    uint64_t cached_epoch;
    unsigned int version;
    uint8_t kind;
    uint8_t tried_compile;
} OvmCallIC;

/* Reuse the PIC bound. A signature is only a cost hint, never a guard.
 * No references or raw argument pointers escape into the admission table. */
typedef struct {
    uint64_t signature, native_min, python_min;
    uint16_t remaining;
    uint8_t samples, cooling, miss_samples;
} OvmTrial;

typedef struct ObjPlan {
    ZaCtxKernel kernel;
    ObjOp *ops;
    PyObject *consts;
    ObjVal const_vals[OVM_MAX_CONSTS];
    PyObject *names;
    PyObject *global_names;
    PyObject *builtins;
    PyObject *expected_globals;
    DictEpoch *globals_epoch;
    DictEpoch *builtins_epoch;
    uint64_t cached_globals_epoch;
    uint64_t cached_builtins_epoch;
    PyObject *globals_cache[OVM_MAX_GLOBALS];
    OvmAttrIC *attr_ics;
    OvmAttrIC *store_ics;
    OvmMethodIC *method_ics;
    OvmCallIC *call_ics;
    OvmInlineGuard *inline_guards;
    uint16_t nops;
    uint8_t nargs;
    uint8_t nregs;
    uint8_t niters;
    uint8_t nglobals;
    uint8_t nattr_ics;
    uint8_t nstore_ics;
    uint8_t nmethod_ics;
    uint8_t ncall_ics;
    uint8_t ninline_guards;
    uint8_t cache_valid;
    uint8_t is_attr_getter;
    uint8_t has_deref;
    uint8_t next_trial;
    OvmTrial trials[MAX_PIC_ENTRIES];
    uint64_t generation;
} ObjPlan;

typedef struct {
    PyObject *obj;
    int64_t cur;
    int64_t stop;
    int64_t step;
    uint8_t kind; /* 0=none, 1=list, 2=tuple, 3=range, 4=pyiter */
} OvmIter;

static EPONA_THREAD_LOCAL ObjVal tls_ovm_regs[OVM_REG_STACK_CAP];
static EPONA_THREAD_LOCAL uint32_t tls_ovm_sp = 0;
static EPONA_THREAD_LOCAL OvmIter tls_ovm_iters[256];
static EPONA_THREAD_LOCAL uint32_t tls_ovm_isp = 0;
/* Saturate at the existing miss budget. A nested Python callback may
 * re-enter the hook, so each top-level trial saves and restores this. */
static EPONA_THREAD_LOCAL uint8_t tls_ovm_misses;
static EPONA_THREAD_LOCAL PyObject *tls_ovm_top_closure = NULL;

static PyObject *g_ovm_init_str = NULL;
static PyObject *g_ovm_append_str = NULL;
static PyObject *g_ovm_pop_str = NULL;
static PyObject *g_ovm_func_str = NULL;

static uint64_t g_ovm_entries, g_ovm_exits, g_ovm_backoffs, g_ovm_skipped, g_ovm_ns;
static uint64_t g_ovm_attr_misses = 0;
static uint64_t g_ovm_store_misses = 0;
static uint64_t g_ovm_method_misses = 0;
static uint64_t g_ovm_call_slow = 0;
static uint64_t g_ovm_binop_slow = 0;
static uint64_t g_ovm_cmp_slow = 0;

static inline void ovm_ensure_strings(void) {
    if (!g_ovm_init_str) g_ovm_init_str = PyUnicode_InternFromString("__init__");
    if (!g_ovm_append_str) g_ovm_append_str = PyUnicode_InternFromString("append");
    if (!g_ovm_pop_str) g_ovm_pop_str = PyUnicode_InternFromString("pop");
    if (!g_ovm_func_str) g_ovm_func_str = PyUnicode_InternFromString("__func__");
}

static inline void ov_set_obj_steal(ObjVal *slot, PyObject *obj) {
    if (EPONA_UNLIKELY(slot->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)slot->bits;
        slot->bits = (uintptr_t)obj;
        slot->tag = OV_OBJ;
        Py_DECREF(old);
    } else {
        slot->bits = (uintptr_t)obj;
        slot->tag = OV_OBJ;
    }
}

static inline void ov_set_obj_newref(ObjVal *slot, PyObject *obj) {
    Py_INCREF(obj);
    ov_set_obj_steal(slot, obj);
}

static inline void ov_set_borrowed(ObjVal *slot, PyObject *obj) {
    if (EPONA_UNLIKELY(slot->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)slot->bits;
        slot->bits = (uintptr_t)obj;
        slot->tag = OV_BORROWED;
        Py_DECREF(old);
    } else {
        slot->bits = (uintptr_t)obj;
        slot->tag = OV_BORROWED;
    }
}

static inline void ov_set_f64(ObjVal *slot, double d) {
    if (EPONA_UNLIKELY(slot->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)slot->bits;
        memcpy(&slot->bits, &d, sizeof(d));
        slot->tag = OV_F64;
        Py_DECREF(old);
    } else {
        memcpy(&slot->bits, &d, sizeof(d));
        slot->tag = OV_F64;
    }
}

static inline void ov_set_i64(ObjVal *slot, int64_t x) {
    if (EPONA_UNLIKELY(slot->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)slot->bits;
        slot->bits = (uint64_t)x;
        slot->tag = OV_I64;
        Py_DECREF(old);
    } else {
        slot->bits = (uint64_t)x;
        slot->tag = OV_I64;
    }
}

/* An unboxed number cannot acquire two independent Python identities.
 * Retain scalar temporaries only for a single immediate use that kills the
 * register. Otherwise materialize at the producer, before a copy or escape.
 * CPython 3.12 also interns -5..256, so those integers can never split. */
static inline int ov_single_use(const ObjOp *next, const ObjOp *end, uint8_t dst) {
    return next < end && next->dst == dst &&
           (next->op == OVM_BINOP || next->op == OVM_CMP) &&
           ((next->a == dst) != (next->b == dst));
}

static inline int ov_publish_i64(ObjVal *regs, uint8_t dst, const ObjOp *next,
                                 const ObjOp *end, int64_t value) {
    if ((value >= -5 && value <= 256) || ov_single_use(next, end, dst)) {
        ov_set_i64(&regs[dst], value);
    } else {
        PyObject *obj = PyLong_FromLongLong(value);
        if (!obj) return 0;
        ov_set_obj_steal(&regs[dst], obj);
    }
    return 1;
}

static inline int ov_publish_f64(ObjVal *regs, uint8_t dst, const ObjOp *next,
                                 const ObjOp *end, double value) {
    if (ov_single_use(next, end, dst)) {
        ov_set_f64(&regs[dst], value);
    } else {
        PyObject *obj = PyFloat_FromDouble(value);
        if (!obj) return 0;
        ov_set_obj_steal(&regs[dst], obj);
    }
    return 1;
}

static inline void ov_set_bool(ObjVal *slot, int b) {
    if (EPONA_UNLIKELY(slot->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)slot->bits;
        slot->bits = (uint64_t)(b != 0);
        slot->tag = OV_BOOL;
        Py_DECREF(old);
    } else {
        slot->bits = (uint64_t)(b != 0);
        slot->tag = OV_BOOL;
    }
}

static inline void ov_set_from_borrowed(ObjVal *slot, PyObject *v) {
    if (v == Py_True) {
        ov_set_bool(slot, 1);
    } else if (v == Py_False) {
        ov_set_bool(slot, 0);
    } else if (v == Py_None) {
        ov_set_borrowed(slot, Py_None);
    } else {
        ov_set_obj_newref(slot, v);
    }
}

static inline void ov_set_from_steal(ObjVal *slot, PyObject *v) {
    if (v == Py_True) {
        ov_set_bool(slot, 1);
    } else if (v == Py_False) {
        ov_set_bool(slot, 0);
    } else if (v == Py_None) {
        ov_set_borrowed(slot, Py_None);
    } else {
        ov_set_obj_steal(slot, v);
    }
}

static inline void ov_move_steal(ObjVal *dst, const ObjVal *src) {
    if (EPONA_UNLIKELY(dst->tag == OV_OBJ)) {
        PyObject *old = (PyObject *)(uintptr_t)dst->bits;
        *dst = *src;
        Py_DECREF(old);
    } else {
        *dst = *src;
    }
}

static inline void ov_copy(ObjVal *dst, const ObjVal *src) {
    if (dst == src) return;
    if (OV_IS_OBJ(*src)) {
        PyObject *o = (PyObject *)(uintptr_t)src->bits;
        if (o == Py_None) ov_set_borrowed(dst, Py_None);
        else ov_set_obj_newref(dst, o);
    } else {
        ov_move_steal(dst, src);
    }
}

static inline PyObject *ov_to_new_ref(const ObjVal *v) {
    switch (v->tag) {
        case OV_OBJ:
        case OV_BORROWED:
            return Py_NewRef((PyObject *)(uintptr_t)v->bits);
        case OV_F64: {
            double d;
            memcpy(&d, &v->bits, sizeof(d));
            return PyFloat_FromDouble(d);
        }
        case OV_I64:
            return PyLong_FromLongLong((long long)(int64_t)v->bits);
        case OV_BOOL:
            return Py_NewRef(v->bits ? Py_True : Py_False);
        default:
            PyErr_SetString(PyExc_UnboundLocalError, "cannot access local variable before assignment");
            return NULL;
    }
}

static inline PyObject *ov_into_new_ref(ObjVal *v) {
    switch (v->tag) {
        case OV_OBJ: {
            PyObject *o = (PyObject *)(uintptr_t)v->bits;
            v->tag = OV_NONE;
            return o;
        }
        case OV_BORROWED:
            return Py_NewRef((PyObject *)(uintptr_t)v->bits);
        case OV_F64: {
            double d;
            memcpy(&d, &v->bits, sizeof(d));
            return PyFloat_FromDouble(d);
        }
        case OV_I64:
            return PyLong_FromLongLong((long long)(int64_t)v->bits);
        case OV_BOOL:
            return Py_NewRef(v->bits ? Py_True : Py_False);
        default:
            PyErr_SetString(PyExc_UnboundLocalError, "cannot access local variable before assignment");
            return NULL;
    }
}

static inline int ov_as_i64(const ObjVal *v, int64_t *out) {
    if (v->tag == OV_I64 || v->tag == OV_BOOL) { *out = (int64_t)v->bits; return 1; }
    if (OV_IS_OBJ(*v)) {
        PyObject *o = (PyObject *)(uintptr_t)v->bits;
        if (PyLong_CheckExact(o) && _PyLong_IsCompact((PyLongObject *)o)) {
            *out = (int64_t)_PyLong_CompactValue((PyLongObject *)o);
            return 1;
        }
        if (PyBool_Check(o)) { *out = (o == Py_True) ? 1 : 0; return 1; }
    }
    return 0;
}

static inline int ov_as_f64(const ObjVal *v, double *out) {
    if (v->tag == OV_F64) { memcpy(out, &v->bits, sizeof(*out)); return 1; }
    if (v->tag == OV_I64) { *out = (double)(int64_t)v->bits; return 1; }
    if (v->tag == OV_BOOL) { *out = v->bits ? 1.0 : 0.0; return 1; }
    if (OV_IS_OBJ(*v)) {
        PyObject *o = (PyObject *)(uintptr_t)v->bits;
        if (PyFloat_CheckExact(o)) { *out = PyFloat_AS_DOUBLE(o); return 1; }
        if (PyLong_CheckExact(o) && _PyLong_IsCompact((PyLongObject *)o)) {
            *out = (double)_PyLong_CompactValue((PyLongObject *)o);
            return 1;
        }
        if (PyBool_Check(o)) { *out = (o == Py_True) ? 1.0 : 0.0; return 1; }
    }
    return 0;
}

static inline int ov_is_exact_float(const ObjVal *v) {
    if (v->tag == OV_F64) return 1;
    if (OV_IS_OBJ(*v)) return PyFloat_CheckExact((PyObject *)(uintptr_t)v->bits);
    return 0;
}

static inline int ov_is_truthy(const ObjVal *v) {
    switch (v->tag) {
        case OV_BOOL:
        case OV_I64:
            return v->bits != 0;
        case OV_F64: {
            double d;
            memcpy(&d, &v->bits, sizeof(d));
            return d != 0.0;
        }
        case OV_OBJ:
        case OV_BORROWED: {
            PyObject *o = (PyObject *)(uintptr_t)v->bits;
            if (o == Py_True) return 1;
            if (o == Py_False || o == Py_None) return 0;
            if (PyLong_CheckExact(o) && _PyLong_IsCompact((PyLongObject *)o))
                return _PyLong_CompactValue((PyLongObject *)o) != 0;
            if (PyFloat_CheckExact(o)) return PyFloat_AS_DOUBLE(o) != 0.0;
            if (PyList_CheckExact(o)) return PyList_GET_SIZE(o) != 0;
            if (PyTuple_CheckExact(o)) return PyTuple_GET_SIZE(o) != 0;
            return PyObject_IsTrue(o);
        }
        default:
            PyErr_SetString(PyExc_UnboundLocalError, "cannot access local variable before assignment");
            return -1;
    }
}

static inline int ovm_i64_floordiv(int64_t a, int64_t b, int64_t *out) {
    if (b == 0 || (a == INT64_MIN && b == -1)) return 0;
    int64_t q = a / b;
    int64_t r = a % b;
    if (r != 0 && ((r < 0) != (b < 0))) q--;
    *out = q;
    return 1;
}

static inline int ovm_i64_mod(int64_t a, int64_t b, int64_t *out) {
    if (b == 0 || (a == INT64_MIN && b == -1)) return 0;
    int64_t r = a % b;
    if (r != 0 && ((r < 0) != (b < 0))) r += b;
    *out = r;
    return 1;
}

/* Forward declarations */
static PyObject *run_obj_vm(const void *context, PyObject *const *args, Py_ssize_t nargs,
                            PyObject *globals, int *guard_failed);
static int ovm_exec_val(ObjPlan *plan, PyThreadState *ts, const ObjVal *vargs, Py_ssize_t nargs,
                        PyObject *globals, PyObject *builtins, int depth, ObjVal *out_val);
static PyObject *ovm_exec_top(ObjPlan *plan, PyThreadState *ts, PyObject *const *args,
                              Py_ssize_t nargs, PyObject *globals, PyObject *closure);

static EPONA_COLD ObjPlan *ovm_get_or_compile_plan(PyFunctionObject *fn, PyObject *const *args,
                                                   Py_ssize_t nargs, uint8_t *tried_flag,
                                                   PyObject **out_lib_ref) {
    *out_lib_ref = NULL;
    /* Nested VM frames have no closure vector of their own. */
    if (fn->func_closure != NULL) return NULL;
    PyCodeObject *code = (PyCodeObject *)fn->func_code;
    if (!code || !PyCode_Check(code)) return NULL;
    CodeMeta *meta = NULL;
    if (code->co_extra != NULL) {
        if (epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&meta) < 0) {
            PyErr_Clear();
            return NULL;
        }
    }
    if (meta && meta != &g_ineligible_sentinel &&
        meta->generation == g_runtime_generation &&
        meta->state == STATE_SPECIALIZED &&
        meta->spec && meta->spec->pic_count == 1 &&
        meta->spec->mono.ctx_fn == run_obj_vm &&
        meta->spec->mono.library != NULL) {
        *out_lib_ref = Py_NewRef(meta->spec->mono.library);
        return (ObjPlan *)meta->spec->mono.ctx_ptr;
    }
    if (*tried_flag || !g_compile_callback || in_hook_callback() || nargs != code->co_argcount) {
        return NULL;
    }
    if (meta && meta->generation == g_runtime_generation &&
        (meta->state == STATE_BLACKLISTED || meta->state == STATE_COMPILING)) {
        *tried_flag = 1;
        return NULL;
    }
    *tried_flag = 1;
    PyObject *arg_tup = PyTuple_New(nargs);
    if (!arg_tup) { PyErr_Clear(); return NULL; }
    for (Py_ssize_t i = 0; i < nargs; i++) {
        PyTuple_SET_ITEM(arg_tup, i, Py_NewRef(args[i]));
    }
    PyObject *cb_args[5] = {
        (PyObject *)code, arg_tup,
        fn->func_globals ? fn->func_globals : Py_None,
        fn->func_builtins ? fn->func_builtins : Py_None,
        (PyObject *)fn
    };
    g_active_callbacks++;
    tls_in_hook_callback = 1;
    PyObject *r = PyObject_Vectorcall(g_compile_callback, cb_args, 5, NULL);
    tls_in_hook_callback = 0;
    g_active_callbacks--;
    Py_XDECREF(r);
    Py_DECREF(arg_tup);
    if (PyErr_Occurred()) { PyErr_Clear(); return NULL; }

    meta = NULL;
    if (code->co_extra != NULL) {
        if (epona_code_get_extra((PyObject *)code, g_extra_idx, (void **)&meta) < 0) {
            PyErr_Clear();
            return NULL;
        }
    }
    if (meta && meta != &g_ineligible_sentinel &&
        meta->generation == g_runtime_generation &&
        meta->state == STATE_SPECIALIZED &&
        meta->spec && meta->spec->pic_count == 1 &&
        meta->spec->mono.ctx_fn == run_obj_vm &&
        meta->spec->mono.library != NULL) {
        *out_lib_ref = Py_NewRef(meta->spec->mono.library);
        return (ObjPlan *)meta->spec->mono.ctx_ptr;
    }
    return NULL;
}

static inline int ovm_refresh_globals(ObjPlan *plan, PyObject *globals, PyObject *builtins) {
    if (EPONA_LIKELY(plan->cache_valid &&
                     globals == plan->expected_globals &&
                     builtins == plan->builtins &&
                     (!plan->globals_epoch || plan->globals_epoch->epoch == plan->cached_globals_epoch) &&
                     (!plan->builtins_epoch || plan->builtins_epoch->epoch == plan->cached_builtins_epoch))) {
        return 1;
    }
    if (!lookup_is_unicode_dict(globals) || !lookup_is_unicode_dict(builtins)) return 0;
    for (uint8_t i = 0; i < plan->nglobals; i++) {
        PyObject *key = PyTuple_GET_ITEM(plan->global_names, i);
        PyObject *val = PyDict_GetItemWithError(globals, key);
        if (!val) {
            if (PyErr_Occurred()) return 0;
            val = PyDict_GetItemWithError(builtins, key);
            if (PyErr_Occurred()) return 0;
        }
        plan->globals_cache[i] = val;
    }
    if (globals == plan->expected_globals && builtins == plan->builtins &&
        plan->globals_epoch && plan->builtins_epoch) {
        plan->cached_globals_epoch = plan->globals_epoch->epoch;
        plan->cached_builtins_epoch = plan->builtins_epoch->epoch;
        plan->cache_valid = 1;
    } else {
        plan->cache_valid = 0;
    }
    return 1;
}

static EPONA_COLD int ovm_load_attr_miss(OvmAttrIC *ic, PyObject *obj, PyObject *name, ObjVal *dst) {
    g_ovm_attr_misses++;
    if (tls_ovm_misses < 16) tls_ovm_misses++;
    if (ic->count < OVM_PIC_WIDTH) {
        PyObject *key_obj = (PyType_Check(obj) && Py_TYPE(obj) == &PyType_Type) ? obj : (PyObject *)Py_TYPE(obj);
        int already = 0;
        for (uint8_t i = 0; i < ic->count; i++) {
            if (PyWeakref_GET_OBJECT(ic->entries[i].type_wr) == key_obj) {
                already = 1;
                break;
            }
        }
        if (!already && PyType_Check(obj) && Py_TYPE(obj) == &PyType_Type) {
            PyTypeObject *cls = (PyTypeObject *)obj;
            if (cls->tp_getattro == PyObject_GenericGetAttr && cls->tp_version_tag &&
                lookup_safe_mro(cls)) {
                PyObject *val = _PyType_Lookup(cls, name);
                if (val && Py_TYPE(val)->tp_descr_get == NULL) {
                    PyObject *wr = PyWeakref_NewRef(obj, NULL);
                    if (wr) {
                        OvmAttrEntry *e = &ic->entries[ic->count++];
                        memset(e, 0, sizeof(*e));
                        e->type_wr = wr;
                        e->type_ptr = obj;
                        e->version = cls->tp_version_tag;
                        e->const_val = val;
                        e->kind = OVM_ATTR_TYPE_CONST;
                        if (val == Py_True) {
                            e->const_ov = (ObjVal){1, OV_BOOL}; e->const_unboxed = 1;
                        } else if (val == Py_False) {
                            e->const_ov = (ObjVal){0, OV_BOOL}; e->const_unboxed = 1;
                        } else if (val == Py_None) {
                            e->const_ov = (ObjVal){(uintptr_t)Py_None, OV_BORROWED}; e->const_unboxed = 1;
                        }
                        ov_set_from_borrowed(dst, val);
                        return 1;
                    }
                    PyErr_Clear();
                }
            }
        } else if (!already) {
            PyTypeObject *type = Py_TYPE(obj);
            if (type->tp_getattro == PyObject_GenericGetAttr && type->tp_version_tag &&
                lookup_safe_mro(type)) {
                LookupField lf = {0};
                if (plan_lookup_field(&lf, type, name)) {
                    PyObject *wr = PyWeakref_NewRef((PyObject *)type, NULL);
                    if (wr) {
                        OvmAttrEntry *e = &ic->entries[ic->count++];
                        memset(e, 0, sizeof(*e));
                        e->type_wr = wr;
                        e->type_ptr = (PyObject *)type;
                        e->version = type->tp_version_tag;
                        if (lf.member_offset) {
                            e->kind = OVM_ATTR_SLOT;
                            e->offset = lf.member_offset;
                        } else if (lf.shared_keys && lf.index >= 0) {
                            e->kind = OVM_ATTR_SHARED;
                            e->shared_keys = lf.shared_keys;
                            e->index = lf.index;
                        } else {
                            Py_DECREF(wr);
                            ic->count--;
                        }
                    } else {
                        PyErr_Clear();
                    }
                }
            }
        }
    }
    PyObject *res = PyObject_GetAttr(obj, name);
    if (!res) return 0;
    ov_set_from_steal(dst, res);
    return 1;
}

static inline int ovm_load_attr_entry(const OvmAttrEntry *e, PyObject *obj,
                                      PyTypeObject *type, ObjVal *dst) {
    if (e->kind == OVM_ATTR_SLOT) {
        if (EPONA_LIKELY(type->tp_version_tag == e->version && e->version != 0)) {
            PyObject *v = *(PyObject **)((char *)obj + e->offset);
            if (EPONA_LIKELY(v != NULL)) {
                ov_set_from_borrowed(dst, v);
                return 1;
            }
        }
    } else if (e->kind == OVM_ATTR_SHARED) {
        if (EPONA_LIKELY(type->tp_version_tag == e->version && e->version != 0)) {
            PyDictOrValues dv = *_PyObject_DictOrValuesPointer(obj);
            if (EPONA_LIKELY(_PyDictOrValues_IsValues(dv))) {
                const PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
                if (EPONA_LIKELY(keys == e->shared_keys)) {
                    PyObject *v = _PyDictOrValues_GetValues(dv)->values[e->index];
                    if (EPONA_LIKELY(v != NULL)) {
                        ov_set_from_borrowed(dst, v);
                        return 1;
                    }
                }
            }
        }
    } else if (e->kind == OVM_ATTR_TYPE_CONST) {
        if (EPONA_LIKELY(PyWeakref_GET_OBJECT(e->type_wr) == obj &&
                         ((PyTypeObject *)obj)->tp_version_tag == e->version &&
                         e->version != 0)) {
            ov_set_from_borrowed(dst, e->const_val);
            return 1;
        }
    }
    return 0;
}

static inline int ovm_load_attr(OvmAttrIC *ic, const ObjVal *obj_v, PyObject *name, ObjVal *dst) {
    if (EPONA_UNLIKELY(!OV_IS_OBJ(*obj_v))) {
        PyObject *o = ov_to_new_ref(obj_v);
        if (!o) return 0;
        PyObject *res = PyObject_GetAttr(o, name);
        Py_DECREF(o);
        if (!res) return 0;
        ov_set_from_steal(dst, res);
        return 1;
    }
    PyObject *obj = (PyObject *)(uintptr_t)obj_v->bits;
    PyTypeObject *type = Py_TYPE(obj);
    uint8_t n = ic->count;
    if (EPONA_LIKELY(n > 0)) {
        if (EPONA_LIKELY(ovm_load_attr_entry(&ic->entries[0], obj, type, dst))) return 1;
        for (uint8_t i = 1; i < n; i++) {
            if (ovm_load_attr_entry(&ic->entries[i], obj, type, dst)) {
                OvmAttrEntry tmp = ic->entries[0];
                ic->entries[0] = ic->entries[i];
                ic->entries[i] = tmp;
                return 1;
            }
        }
    }
    return ovm_load_attr_miss(ic, obj, name, dst);
}

static EPONA_COLD int ovm_load_global_attr_slow(
    ObjPlan *plan, OvmAttrIC *ic, PyObject *globals, PyObject *builtins,
    uint8_t gidx, uint8_t nidx, ObjVal *dst
) {
    if (!ovm_refresh_globals(plan, globals, builtins)) return 0;
    PyObject *owner = plan->globals_cache[gidx];
    if (!owner) {
        PyErr_Format(PyExc_NameError, "name %R is not defined",
                     PyTuple_GET_ITEM(plan->global_names, gidx));
        return 0;
    }
    PyObject *name = PyTuple_GET_ITEM(plan->names, nidx);
    ObjVal owner_v = {(uintptr_t)owner, OV_BORROWED};
    return ovm_load_attr(ic, &owner_v, name, dst);
}

static inline int ovm_store_into_slot(PyObject **slot, const ObjVal *val_v) {
    PyObject *old = *slot;
    switch (val_v->tag) {
        case OV_BOOL: {
            PyObject *b = val_v->bits ? Py_True : Py_False;
            if (old == b) return 1;
            *slot = b;
            Py_XDECREF(old);
            return 1;
        }
        case OV_F64: {
            double d;
            memcpy(&d, &val_v->bits, sizeof(d));
            PyObject *nf = PyFloat_FromDouble(d);
            if (EPONA_UNLIKELY(!nf)) return 0;
            *slot = nf;
            Py_XDECREF(old);
            return 1;
        }
        case OV_I64: {
            int64_t x = (int64_t)val_v->bits;
            if (old != NULL && PyLong_CheckExact(old) &&
                _PyLong_IsCompact((PyLongObject *)old) &&
                (int64_t)_PyLong_CompactValue((PyLongObject *)old) == x) {
                return 1;
            }
            PyObject *ni = PyLong_FromLongLong((long long)x);
            if (EPONA_UNLIKELY(!ni)) return 0;
            *slot = ni;
            Py_XDECREF(old);
            return 1;
        }
        case OV_OBJ:
        case OV_BORROWED: {
            PyObject *v = (PyObject *)(uintptr_t)val_v->bits;
            if (old == v) return 1;
            *slot = Py_NewRef(v);
            Py_XDECREF(old);
            return 1;
        }
        default:
            PyErr_SetString(PyExc_UnboundLocalError, "cannot access local variable before assignment");
            return 0;
    }
}

static EPONA_COLD int ovm_store_attr_miss(OvmAttrIC *ic, PyObject *obj, PyObject *name, const ObjVal *val_v) {
    g_ovm_store_misses++;
    if (tls_ovm_misses < 16) tls_ovm_misses++;
    PyObject *val = ov_to_new_ref(val_v);
    if (!val) return 0;
    if (PyObject_SetAttr(obj, name, val) < 0) {
        Py_DECREF(val);
        return 0;
    }
    Py_DECREF(val);
    if (ic->count < OVM_PIC_WIDTH) {
        PyTypeObject *type = Py_TYPE(obj);
        if (type->tp_setattro == PyObject_GenericSetAttr && type->tp_version_tag &&
            lookup_safe_mro(type)) {
            int already = 0;
            for (uint8_t i = 0; i < ic->count; i++) {
                if (PyWeakref_GET_OBJECT(ic->entries[i].type_wr) == (PyObject *)type) {
                    already = 1;
                    break;
                }
            }
            if (!already) {
                PyObject *descr = _PyType_Lookup(type, name);
                if (descr && Py_TYPE(descr) == &PyMemberDescr_Type) {
                    const PyMemberDef *m = ((PyMemberDescrObject *)descr)->d_member;
                    if (PyType_IsSubtype(type, PyDescr_TYPE(descr)) && m->flags == 0 &&
                        m->type == T_OBJECT_EX && m->offset > 0 &&
                        m->offset <= type->tp_basicsize - (Py_ssize_t)sizeof(void *)) {
                        PyObject *wr = PyWeakref_NewRef((PyObject *)type, NULL);
                        if (wr) {
                            OvmAttrEntry *e = &ic->entries[ic->count++];
                            memset(e, 0, sizeof(*e));
                            e->type_wr = wr;
                            e->version = type->tp_version_tag;
                            e->offset = m->offset;
                            e->kind = OVM_ATTR_SLOT;
                        } else {
                            PyErr_Clear();
                        }
                    }
                } else if ((!descr || Py_TYPE(descr)->tp_descr_set == NULL) &&
                           lookup_has_shared_values(type)) {
                    PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
                    if (keys && DK_IS_UNICODE(keys)) {
                        Py_ssize_t idx = -1;
                        PyDictUnicodeEntry *ents = DK_UNICODE_ENTRIES(keys);
                        for (Py_ssize_t k = 0; k < keys->dk_nentries; k++) {
                            if (ents[k].me_key && PyUnicode_Compare(ents[k].me_key, name) == 0) {
                                idx = k;
                                break;
                            }
                        }
                        if (idx >= 0 && idx < SHARED_KEYS_MAX_SIZE) {
                            PyObject *wr = PyWeakref_NewRef((PyObject *)type, NULL);
                            if (wr) {
                                OvmAttrEntry *e = &ic->entries[ic->count++];
                                memset(e, 0, sizeof(*e));
                                e->type_wr = wr;
                                e->version = type->tp_version_tag;
                                e->shared_keys = keys;
                                e->index = idx;
                                e->kind = OVM_ATTR_SHARED;
                            } else {
                                PyErr_Clear();
                            }
                        }
                    }
                }
            }
        }
    }
    return 1;
}

static inline int ovm_store_attr_entry(const OvmAttrEntry *e, PyObject *obj,
                                       PyTypeObject *type, const ObjVal *val_v) {
    if (EPONA_LIKELY(type->tp_version_tag == e->version && e->version != 0)) {
        if (e->kind == OVM_ATTR_SLOT) {
            PyObject **slot = (PyObject **)((char *)obj + e->offset);
            return ovm_store_into_slot(slot, val_v) ? 1 : 0;
        }
        if (e->kind == OVM_ATTR_SHARED) {
            PyDictOrValues dv = *_PyObject_DictOrValuesPointer(obj);
            if (EPONA_LIKELY(_PyDictOrValues_IsValues(dv))) {
                const PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
                if (EPONA_LIKELY(keys == e->shared_keys)) {
                    PyDictValues *vals = _PyDictOrValues_GetValues(dv);
                    PyObject **slot = &vals->values[e->index];
                    if (EPONA_LIKELY(*slot != NULL)) {
                        return ovm_store_into_slot(slot, val_v) ? 1 : 0;
                    }
                    if (((uint8_t *)vals)[-2] + 2 < ((uint8_t *)vals)[-1]) {
                        PyObject *nv = ov_to_new_ref(val_v);
                        if (EPONA_UNLIKELY(!nv)) return 0;
                        *slot = nv;
                        _PyDictValues_AddToInsertionOrder(vals, e->index);
                        return 1;
                    }
                }
            }
        }
    }
    return -1;
}

static inline int ovm_store_attr(OvmAttrIC *ic, const ObjVal *obj_v, PyObject *name, const ObjVal *val_v) {
    if (EPONA_UNLIKELY(!OV_IS_OBJ(*obj_v))) {
        PyObject *o = ov_to_new_ref(obj_v);
        if (!o) return 0;
        PyObject *val = ov_to_new_ref(val_v);
        if (!val) { Py_DECREF(o); return 0; }
        int rc = PyObject_SetAttr(o, name, val);
        Py_DECREF(o);
        Py_DECREF(val);
        return rc >= 0;
    }
    PyObject *obj = (PyObject *)(uintptr_t)obj_v->bits;
    PyTypeObject *type = Py_TYPE(obj);
    uint8_t n = ic->count;
    if (EPONA_LIKELY(n > 0)) {
        int rc = ovm_store_attr_entry(&ic->entries[0], obj, type, val_v);
        if (EPONA_LIKELY(rc >= 0)) return rc;
        for (uint8_t i = 1; i < n; i++) {
            rc = ovm_store_attr_entry(&ic->entries[i], obj, type, val_v);
            if (rc >= 0) {
                OvmAttrEntry tmp = ic->entries[0];
                ic->entries[0] = ic->entries[i];
                ic->entries[i] = tmp;
                return rc;
            }
        }
    }
    return ovm_store_attr_miss(ic, obj, name, val_v);
}

static inline int ovm_fill_dict_guard(
    PyTypeObject *type, PyObject *name,
    uint8_t *dict_mode, const PyDictKeysObject **method_keys,
    Py_ssize_t *dk_entries, Py_ssize_t *shadow_index, Py_ssize_t *dict_offset
) {
    *shadow_index = -1;
    *method_keys = NULL;
    *dk_entries = 0;
    *dict_offset = 0;
    if (type->tp_dictoffset == 0 && !(type->tp_flags & Py_TPFLAGS_MANAGED_DICT)) {
        *dict_mode = 0;
        return 1;
    }
    if (lookup_has_shared_values(type)) {
        PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
        if (!keys || !DK_IS_UNICODE(keys)) return 0;
        *dict_mode = 1;
        *method_keys = keys;
        *dk_entries = keys->dk_nentries;
        PyDictUnicodeEntry *ents = DK_UNICODE_ENTRIES(keys);
        for (Py_ssize_t k = 0; k < *dk_entries; k++) {
            if (ents[k].me_key && PyUnicode_Compare(ents[k].me_key, name) == 0) {
                *shadow_index = k;
                break;
            }
        }
        return 1;
    }
    if (type->tp_flags & Py_TPFLAGS_MANAGED_DICT) {
        *dict_mode = 2;
        return 1;
    }
    if (type->tp_dictoffset > 0) {
        *dict_mode = 3;
        *dict_offset = type->tp_dictoffset;
        return 1;
    }
    return 0;
}

static inline int ovm_check_unshadowed(
    PyObject *recv, uint8_t dict_mode, const PyDictKeysObject *method_keys,
    Py_ssize_t dk_entries, Py_ssize_t shadow_index, Py_ssize_t dict_offset, PyObject *name
) {
    if (dict_mode == 0) return 1;
    if (EPONA_LIKELY(dict_mode == 1)) {
        PyTypeObject *type = Py_TYPE(recv);
        PyDictOrValues storage = *_PyObject_DictOrValuesPointer(recv);
        if (EPONA_LIKELY(_PyDictOrValues_IsValues(storage))) {
            const PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
            if (EPONA_UNLIKELY(!keys || keys != method_keys || keys->dk_nentries != dk_entries))
                return 0;
            return shadow_index < 0 || !_PyDictOrValues_GetValues(storage)->values[shadow_index];
        }
        PyObject *dict = _PyDictOrValues_GetDict(storage);
        if (EPONA_LIKELY(dict == NULL)) return 1;
        return lookup_is_unicode_dict(dict) && !PyDict_GetItemWithError(dict, name) && !PyErr_Occurred();
    }
    if (dict_mode == 2) {
        PyDictOrValues storage = *_PyObject_DictOrValuesPointer(recv);
        if (EPONA_LIKELY(!_PyDictOrValues_IsValues(storage))) {
            PyObject *dict = _PyDictOrValues_GetDict(storage);
            if (EPONA_LIKELY(dict == NULL)) return 1;
            return lookup_is_unicode_dict(dict) && !PyDict_GetItemWithError(dict, name) && !PyErr_Occurred();
        }
        return 0;
    }
    PyObject *dict = *(PyObject **)((char *)recv + dict_offset);
    if (EPONA_LIKELY(dict == NULL)) return 1;
    return lookup_is_unicode_dict(dict) && !PyDict_GetItemWithError(dict, name) && !PyErr_Occurred();
}

static inline int ovm_method_unshadowed(PyObject *recv, const OvmMethodEntry *e, PyObject *name) {
    return ovm_check_unshadowed(recv, e->dict_mode, e->method_keys, e->dk_entries,
                                e->shadow_index, e->dict_offset, name);
}

static EPONA_COLD int ovm_inline_guard_miss(OvmInlineGuard *g, PyObject *recv) {
    PyTypeObject *tp = Py_TYPE(recv);
    if (PyWeakref_GET_OBJECT(g->func_wr) != g->func_ptr ||
        PyFunction_GET_CODE(g->func_ptr) != (PyObject *)g->code_ptr) {
        return 0;
    }
    for (uint8_t i = 1; i < g->count; i++) {
        OvmInlineTypeEntry *te = &g->entries[i];
        if (tp->tp_version_tag == te->version && te->version != 0) {
            if (ovm_check_unshadowed(recv, te->dict_mode, te->method_keys,
                                     te->dk_entries, te->shadow_index, te->dict_offset, g->name)) {
                OvmInlineTypeEntry tmp = g->entries[0];
                g->entries[0] = *te;
                g->entries[i] = tmp;
                return 1;
            }
            return 0;
        }
    }
    /* Polymorphic inherited-method extension: if this subclass resolves to the exact
     * same function object with a safe MRO, cache its tp_version_tag! */
    if (g->count < OVM_PIC_WIDTH && tp->tp_getattro == PyObject_GenericGetAttr &&
        tp->tp_version_tag && lookup_safe_mro(tp)) {
        int already = 0;
        for (uint8_t i = 0; i < g->count; i++) {
            if (PyWeakref_GET_OBJECT(g->entries[i].type_wr) == (PyObject *)tp) {
                already = 1;
                break;
            }
        }
        if (!already && _PyType_Lookup(tp, g->name) == g->func_ptr) {
            OvmInlineTypeEntry te;
            memset(&te, 0, sizeof(te));
            if (ovm_fill_dict_guard(tp, g->name, &te.dict_mode, &te.method_keys,
                                    &te.dk_entries, &te.shadow_index, &te.dict_offset)) {
                PyObject *twr = PyWeakref_NewRef((PyObject *)tp, NULL);
                if (twr) {
                    te.type_wr = twr;
                    te.version = tp->tp_version_tag;
                    g->entries[g->count++] = te;
                    return ovm_check_unshadowed(recv, te.dict_mode, te.method_keys,
                                                te.dk_entries, te.shadow_index, te.dict_offset, g->name);
                }
                PyErr_Clear();
            }
        }
    }
    return 0;
}

static inline int ovm_inline_guard_hit(OvmInlineGuard *g, const ObjVal *recv_v) {
    if (EPONA_UNLIKELY(!OV_IS_OBJ(*recv_v))) return 0;
    PyObject *recv = (PyObject *)(uintptr_t)recv_v->bits;
    PyTypeObject *tp = Py_TYPE(recv);
    if (EPONA_LIKELY(g->count > 0 && tp->tp_version_tag == g->entries[0].version &&
                     g->entries[0].version != 0 &&
                     PyWeakref_GET_OBJECT(g->func_wr) == g->func_ptr &&
                     PyFunction_GET_CODE(g->func_ptr) == (PyObject *)g->code_ptr)) {
        const OvmInlineTypeEntry *te = &g->entries[0];
        if (EPONA_LIKELY(ovm_check_unshadowed(recv, te->dict_mode, te->method_keys,
                                              te->dk_entries, te->shadow_index,
                                              te->dict_offset, g->name))) {
            return 1;
        }
        return 0;
    }
    return ovm_inline_guard_miss(g, recv);
}

static EPONA_COLD int ovm_call_method_miss(
    OvmMethodIC *ic, PyThreadState *ts, PyObject *recv, PyObject *name,
    const ObjVal *arg_regs, Py_ssize_t argc, int depth, ObjVal *out_val
) {
    g_ovm_method_misses++;
    int recv_is_type = (PyType_Check(recv) && Py_TYPE(recv) == &PyType_Type);
    PyTypeObject *type = Py_TYPE(recv);
    PyObject *key_obj = recv_is_type ? recv : (PyObject *)type;
    unsigned int key_ver = recv_is_type ? ((PyTypeObject *)recv)->tp_version_tag : type->tp_version_tag;

    OvmMethodEntry *matched_entry = NULL;
    for (uint8_t i = 0; i < ic->count; i++) {
        if (PyWeakref_GET_OBJECT(ic->entries[i].type_wr) == key_obj &&
            key_ver == ic->entries[i].version &&
            ic->entries[i].version != 0) {
            matched_entry = &ic->entries[i];
            break;
        }
    }

    if (!matched_entry && ic->count < OVM_PIC_WIDTH) {
        ovm_ensure_strings();
        if (recv_is_type) {
            PyTypeObject *cls = (PyTypeObject *)recv;
            if (cls->tp_version_tag && lookup_safe_mro(cls)) {
                PyObject *descr = _PyType_Lookup(cls, name);
                if (descr && (Py_TYPE(descr) == &PyStaticMethod_Type || Py_TYPE(descr) == &PyClassMethod_Type)) {
                    int is_cls = (Py_TYPE(descr) == &PyClassMethod_Type);
                    PyObject *fn = PyObject_GetAttr(descr, g_ovm_func_str);
                    if (!fn) {
                        PyErr_Clear();
                    } else {
                        if (PyFunction_Check(fn)) {
                            PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
                            Py_ssize_t need = is_cls ? (argc + 1) : argc;
                            if (code && PyCode_Check(code) && code->co_argcount == need &&
                                code->co_kwonlyargcount == 0 && !code->co_nfreevars && !code->co_ncellvars) {
                                PyObject *twr = PyWeakref_NewRef(recv, NULL);
                                PyObject *fwr = PyWeakref_NewRef(fn, NULL);
                                PyObject *cwr = PyWeakref_NewRef((PyObject *)code, NULL);
                                if (twr && fwr && cwr) {
                                    OvmMethodEntry *e = &ic->entries[ic->count++];
                                    memset(e, 0, sizeof(*e));
                                    e->type_wr = twr;
                                    e->func_wr = fwr;
                                    e->code_wr = cwr;
                                    e->func_ptr = fn;
                                    e->cached_code = code;
                                    e->cached_globals = ((PyFunctionObject *)fn)->func_globals;
                                    e->cached_builtins = ((PyFunctionObject *)fn)->func_builtins;
                                    e->version = cls->tp_version_tag;
                                    e->kind = is_cls ? OVM_METH_CLASS_PLAN : OVM_METH_STATIC_PLAN;
                                    matched_entry = e;
                                } else {
                                    Py_XDECREF(twr); Py_XDECREF(fwr); Py_XDECREF(cwr);
                                    PyErr_Clear();
                                }
                            }
                        }
                        Py_DECREF(fn);
                    }
                }
            }
        } else {
            int is_list_like = (type == &PyList_Type) ||
                (PyType_IsSubtype(type, &PyList_Type) &&
                 type->tp_getattro == PyObject_GenericGetAttr &&
                 type->tp_version_tag && lookup_safe_mro(type));
            if (is_list_like) {
                PyObject *m_obj = _PyType_Lookup(type, name);
                if ((name == g_ovm_append_str || PyUnicode_Compare(name, g_ovm_append_str) == 0) &&
                    argc == 1 && m_obj && m_obj == _PyType_Lookup(&PyList_Type, g_ovm_append_str)) {
                    PyObject *wr = PyWeakref_NewRef((PyObject *)type, NULL);
                    if (wr) {
                        OvmMethodEntry *e = &ic->entries[ic->count++];
                        memset(e, 0, sizeof(*e));
                        e->type_wr = wr;
                        e->version = type->tp_version_tag;
                        e->kind = OVM_METH_LIST_APP;
                        if (!ovm_fill_dict_guard(type, name, &e->dict_mode, &e->method_keys,
                                                 &e->dk_entries, &e->shadow_index, &e->dict_offset)) {
                            Py_DECREF(wr);
                            ic->count--;
                            goto fallback_call;
                        }
                        if (ovm_method_unshadowed(recv, e, name)) {
                            PyObject *item = ov_to_new_ref(&arg_regs[0]);
                            if (!item) return 0;
                            int rc = PyList_Append(recv, item);
                            Py_DECREF(item);
                            if (rc < 0) return 0;
                            if (out_val) *out_val = (ObjVal){(uintptr_t)Py_None, OV_BORROWED};
                            return 1;
                        }
                        goto fallback_call;
                    }
                    PyErr_Clear();
                } else if ((name == g_ovm_pop_str || PyUnicode_Compare(name, g_ovm_pop_str) == 0) &&
                           argc <= 1 && m_obj && m_obj == _PyType_Lookup(&PyList_Type, g_ovm_pop_str)) {
                    PyObject *wr = PyWeakref_NewRef((PyObject *)type, NULL);
                    if (wr) {
                        OvmMethodEntry *e = &ic->entries[ic->count++];
                        memset(e, 0, sizeof(*e));
                        e->type_wr = wr;
                        e->version = type->tp_version_tag;
                        e->kind = OVM_METH_LIST_POP;
                        if (!ovm_fill_dict_guard(type, name, &e->dict_mode, &e->method_keys,
                                                 &e->dk_entries, &e->shadow_index, &e->dict_offset)) {
                            Py_DECREF(wr);
                            ic->count--;
                        } else {
                            matched_entry = e;
                        }
                    } else {
                        PyErr_Clear();
                    }
                }
            }
            if (!matched_entry && ic->count < OVM_PIC_WIDTH && type != &PyList_Type &&
                type->tp_getattro == PyObject_GenericGetAttr &&
                type->tp_version_tag && lookup_safe_mro(type)) {
                PyObject *fn = _PyType_Lookup(type, name);
                if (fn && PyFunction_Check(fn)) {
                    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
                    if (code && PyCode_Check(code) && code->co_argcount == argc + 1 &&
                        code->co_kwonlyargcount == 0) {
                        PyObject *twr = PyWeakref_NewRef((PyObject *)type, NULL);
                        PyObject *fwr = PyWeakref_NewRef(fn, NULL);
                        PyObject *cwr = PyWeakref_NewRef((PyObject *)code, NULL);
                        if (twr && fwr && cwr) {
                            OvmMethodEntry *e = &ic->entries[ic->count++];
                            memset(e, 0, sizeof(*e));
                            e->type_wr = twr;
                            e->func_wr = fwr;
                            e->code_wr = cwr;
                            e->func_ptr = fn;
                            e->cached_code = code;
                            e->cached_globals = ((PyFunctionObject *)fn)->func_globals;
                            e->cached_builtins = ((PyFunctionObject *)fn)->func_builtins;
                            e->version = type->tp_version_tag;
                            e->kind = (!code->co_nfreevars && !code->co_ncellvars)
                                    ? OVM_METH_PY_PLAN : OVM_METH_PY_FALLBACK;
                            if (!ovm_fill_dict_guard(type, name, &e->dict_mode, &e->method_keys,
                                                     &e->dk_entries, &e->shadow_index, &e->dict_offset)) {
                                Py_DECREF(twr); Py_DECREF(fwr); Py_DECREF(cwr);
                                ic->count--;
                                goto fallback_call;
                            }
                            matched_entry = e;
                        } else {
                            Py_XDECREF(twr); Py_XDECREF(fwr); Py_XDECREF(cwr);
                            PyErr_Clear();
                        }
                    }
                } else if (fn && Py_TYPE(fn) == &PyMethodDescr_Type) {
                    PyObject *twr = PyWeakref_NewRef((PyObject *)type, NULL);
                    if (twr) {
                        OvmMethodEntry *e = &ic->entries[ic->count++];
                        memset(e, 0, sizeof(*e));
                        e->type_wr = twr;
                        e->func_ptr = fn; /* Borrowed; alive while tp_version_tag == e->version */
                        e->version = type->tp_version_tag;
                        if (type == &PyDict_Type && (argc == 1 || argc == 2) &&
                            PyUnicode_CompareWithASCIIString(name, "get") == 0) {
                            e->kind = OVM_METH_DICT_GET;
                            e->dict_mode = 0;
                            matched_entry = e;
                        } else if (ovm_fill_dict_guard(type, name, &e->dict_mode, &e->method_keys,
                                                       &e->dk_entries, &e->shadow_index, &e->dict_offset)) {
                            e->kind = OVM_METH_CMETH_DESCR;
                            matched_entry = e;
                        } else {
                            Py_DECREF(twr);
                            ic->count--;
                        }
                    } else {
                        PyErr_Clear();
                    }
                }
            }
        }
    }

    if (matched_entry && matched_entry->kind == OVM_METH_CMETH_DESCR) {
        PyObject *box_args[9];
        uint8_t owned_mask = 0;
        box_args[0] = recv;
        for (Py_ssize_t k = 0; k < argc; k++) {
            if (OV_IS_OBJ(arg_regs[k])) {
                box_args[1 + k] = (PyObject *)(uintptr_t)arg_regs[k].bits;
            } else {
                box_args[1 + k] = ov_to_new_ref(&arg_regs[k]);
                if (!box_args[1 + k]) {
                    for (Py_ssize_t j = 0; j < k; j++)
                        if (owned_mask & (1u << j)) Py_DECREF(box_args[1 + j]);
                    return 0;
                }
                owned_mask |= (uint8_t)(1u << k);
            }
        }
        g_ovm_exits++;
        PyObject *res = PyObject_Vectorcall(matched_entry->func_ptr, box_args, (size_t)(argc + 1), NULL);
        for (Py_ssize_t j = 0; j < argc; j++)
            if (owned_mask & (1u << j)) Py_DECREF(box_args[1 + j]);
        if (!res) return 0;
        if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, res); }
        else Py_DECREF(res);
        return 1;
    }

    if (matched_entry &&
        (matched_entry->kind == OVM_METH_PY_PLAN ||
         matched_entry->kind == OVM_METH_STATIC_PLAN ||
         matched_entry->kind == OVM_METH_CLASS_PLAN ||
         matched_entry->kind == OVM_METH_PY_FALLBACK)) {
        PyObject *fn = PyWeakref_GET_OBJECT(matched_entry->func_wr);
        PyObject *code = PyWeakref_GET_OBJECT(matched_entry->code_wr);
        int is_static = (matched_entry->kind == OVM_METH_STATIC_PLAN);
        int is_class = (matched_entry->kind == OVM_METH_CLASS_PLAN);
        int ok_unshadowed = (is_static || is_class) ? 1 : ovm_method_unshadowed(recv, matched_entry, name);
        if (fn == matched_entry->func_ptr && code == (PyObject *)matched_entry->cached_code &&
            PyFunction_GET_CODE(fn) == code && ok_unshadowed) {
            Py_ssize_t total_args = is_static ? argc : (argc + 1);
            PyObject *box_args[9];
            Py_ssize_t off = 0;
            if (!is_static) {
                box_args[0] = Py_NewRef(recv);
                off = 1;
            }
            for (Py_ssize_t k = 0; k < argc; k++) {
                box_args[off + k] = ov_to_new_ref(&arg_regs[k]);
                if (!box_args[off + k]) {
                    for (Py_ssize_t j = 0; j < off + k; j++) Py_DECREF(box_args[j]);
                    return 0;
                }
            }
            if (matched_entry->kind != OVM_METH_PY_FALLBACK) {
                PyObject *lib_ref = NULL;
                ObjPlan *callee = ovm_get_or_compile_plan(
                    (PyFunctionObject *)fn, box_args, total_args,
                    &matched_entry->tried_compile, &lib_ref);
                if (callee && lib_ref && depth < OVM_MAX_DEPTH &&
                    !epona_tracing_active(ts) &&
                    !epona_monitoring_active(ts, (PyCodeObject *)code) &&
                    epona_c_stack_has_headroom(ts)) {
                    matched_entry->cached_plan = callee;
                    matched_entry->cached_cap = lib_ref;
                    matched_entry->cached_globals = ((PyFunctionObject *)fn)->func_globals;
                    matched_entry->cached_builtins = ((PyFunctionObject *)fn)->func_builtins;
                    matched_entry->cached_epoch = g_ovm_plan_epoch;
                    ObjVal vargs[9];
                    if (!is_static) vargs[0] = (ObjVal){(uintptr_t)recv, OV_BORROWED};
                    for (Py_ssize_t k = 0; k < argc; k++) {
                        ObjVal av = arg_regs[k];
                        if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                        vargs[off + k] = av;
                    }
                    int ok = ovm_exec_val(callee, ts, vargs, total_args,
                                          matched_entry->cached_globals,
                                          matched_entry->cached_builtins,
                                          depth + 1, out_val);
                    if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                    Py_DECREF(lib_ref);
                    for (Py_ssize_t k = 0; k < total_args; k++) Py_DECREF(box_args[k]);
                    return ok;
                }
                Py_XDECREF(lib_ref);
                if (matched_entry->tried_compile && !callee && matched_entry->kind == OVM_METH_PY_PLAN) {
                    matched_entry->kind = OVM_METH_PY_FALLBACK;
                }
            }
            g_ovm_exits++;
            PyObject *res = PyObject_Vectorcall(fn, box_args, (size_t)total_args, NULL);
            for (Py_ssize_t k = 0; k < total_args; k++) Py_DECREF(box_args[k]);
            if (!res) return 0;
            if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, res); }
            else Py_DECREF(res);
            return 1;
        }
    }

fallback_call: {
        PyObject *call_buf[10];
        call_buf[1] = Py_NewRef(recv);
        for (Py_ssize_t k = 0; k < argc; k++) {
            call_buf[2 + k] = ov_to_new_ref(&arg_regs[k]);
            if (!call_buf[2 + k]) {
                for (Py_ssize_t j = 1; j < 2 + k; j++) Py_DECREF(call_buf[j]);
                return 0;
            }
        }
        g_ovm_exits++;
        PyObject *res = PyObject_VectorcallMethod(
            name, &call_buf[1], (size_t)(argc + 1) | PY_VECTORCALL_ARGUMENTS_OFFSET, NULL);
        for (Py_ssize_t k = 1; k < 2 + argc; k++) Py_DECREF(call_buf[k]);
        if (!res) return 0;
        if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, res); }
        else Py_DECREF(res);
        return 1;
    }
}

static inline int ovm_try_method_entry(
    OvmMethodEntry *e, PyThreadState *ts, PyObject *recv, PyTypeObject *type,
    PyObject *name, const ObjVal *arg_regs, Py_ssize_t argc, int depth, ObjVal *out_val
) {
    if (EPONA_LIKELY(e->kind == OVM_METH_PY_PLAN)) {
        if (EPONA_LIKELY(type->tp_version_tag == e->version && e->version != 0)) {
            if (EPONA_LIKELY(e->cached_epoch == g_ovm_plan_epoch &&
                             e->cached_plan != NULL &&
                             PyWeakref_GET_OBJECT(e->func_wr) == e->func_ptr &&
                             PyFunction_GET_CODE(e->func_ptr) == (PyObject *)e->cached_code &&
                             ovm_method_unshadowed(recv, e, name) &&
                             !epona_tracing_active(ts) &&
                             !epona_monitoring_active(ts, e->cached_code))) {
                ObjPlan *callee = e->cached_plan;
                if (EPONA_UNLIKELY(callee->is_attr_getter && argc == 0)) {
                    ObjVal self_v = {(uintptr_t)recv, OV_BORROWED};
                    ObjVal tmp = {0, OV_NONE};
                    const ObjOp op0 = callee->ops[0];
                    PyObject *aname = PyTuple_GET_ITEM(callee->names, op0.aux);
                    PyObject *cap = Py_NewRef(e->cached_cap);
                    int ok = ovm_load_attr(&callee->attr_ics[op0.extra], &self_v, aname, &tmp);
                    if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                    Py_DECREF(cap);
                    if (EPONA_UNLIKELY(!ok)) return 0;
                    if (out_val) *out_val = tmp;
                    else if (tmp.tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)tmp.bits);
                    return 1;
                }
                if (EPONA_LIKELY(depth < OVM_MAX_DEPTH && epona_c_stack_has_headroom(ts))) {
                    ObjVal vargs[9];
                    vargs[0] = (ObjVal){(uintptr_t)recv, OV_BORROWED};
                    for (Py_ssize_t k = 0; k < argc; k++) {
                        ObjVal av = arg_regs[k];
                        if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                        vargs[1 + k] = av;
                    }
                    PyObject *cap = Py_NewRef(e->cached_cap);
                    int ok = ovm_exec_val(callee, ts, vargs, argc + 1,
                                          e->cached_globals, e->cached_builtins,
                                          depth + 1, out_val);
                    if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                    Py_DECREF(cap);
                    return ok;
                }
            }
        }
        return -1;
    }
    if (e->kind == OVM_METH_STATIC_PLAN || e->kind == OVM_METH_CLASS_PLAN) {
        if (EPONA_LIKELY(type == &PyType_Type &&
                         ((PyTypeObject *)recv)->tp_version_tag == e->version &&
                         e->version != 0 &&
                         PyWeakref_GET_OBJECT(e->type_wr) == recv &&
                         e->cached_epoch == g_ovm_plan_epoch &&
                         e->cached_plan != NULL &&
                         PyWeakref_GET_OBJECT(e->func_wr) == e->func_ptr &&
                         PyFunction_GET_CODE(e->func_ptr) == (PyObject *)e->cached_code &&
                         depth < OVM_MAX_DEPTH &&
                         !epona_tracing_active(ts) &&
                         !epona_monitoring_active(ts, e->cached_code) &&
                         epona_c_stack_has_headroom(ts))) {
            int is_cls = (e->kind == OVM_METH_CLASS_PLAN);
            ObjVal vargs[9];
            Py_ssize_t off = 0;
            if (is_cls) { vargs[0] = (ObjVal){(uintptr_t)recv, OV_BORROWED}; off = 1; }
            for (Py_ssize_t k = 0; k < argc; k++) {
                ObjVal av = arg_regs[k];
                if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                vargs[off + k] = av;
            }
            PyObject *cap = Py_NewRef(e->cached_cap);
            int ok = ovm_exec_val(e->cached_plan, ts, vargs, off + argc,
                                  e->cached_globals, e->cached_builtins,
                                  depth + 1, out_val);
            if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
            Py_DECREF(cap);
            return ok;
        }
        return -1;
    }
    if (EPONA_LIKELY(type->tp_version_tag == e->version && e->version != 0)) {
        if (e->kind == OVM_METH_LIST_APP && argc == 1) {
            if (EPONA_UNLIKELY(!ovm_method_unshadowed(recv, e, name))) return -1;
            PyObject *item = ov_to_new_ref(&arg_regs[0]);
            if (EPONA_UNLIKELY(!item)) return 0;
            int rc = PyList_Append(recv, item);
            Py_DECREF(item);
            if (EPONA_UNLIKELY(rc < 0)) return 0;
            if (out_val) *out_val = (ObjVal){(uintptr_t)Py_None, OV_BORROWED};
            return 1;
        }
        if (e->kind == OVM_METH_LIST_POP) {
            if (EPONA_UNLIKELY(!ovm_method_unshadowed(recv, e, name))) return -1;
            Py_ssize_t sz = PyList_GET_SIZE(recv);
            if (sz > 0) {
                Py_ssize_t idx = sz - 1;
                if (argc == 1) {
                    int64_t iv;
                    if (!ov_as_i64(&arg_regs[0], &iv)) return -1;
                    idx = (Py_ssize_t)iv;
                    if (idx < 0) idx += sz;
                }
                if (idx >= 0 && idx < sz) {
                    PyObject *item = Py_NewRef(PyList_GET_ITEM(recv, idx));
                    if (PyList_SetSlice(recv, idx, idx + 1, NULL) < 0) {
                        Py_DECREF(item);
                        return 0;
                    }
                    if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, item); }
                    else Py_DECREF(item);
                    return 1;
                }
            }
            return -1;
        }
        if (e->kind == OVM_METH_CMETH_DESCR) {
            if (EPONA_UNLIKELY(e->dict_mode != 0 && !ovm_method_unshadowed(recv, e, name))) return -1;
            PyObject *box_args[9];
            uint8_t owned_mask = 0;
            box_args[0] = recv;
            for (Py_ssize_t k = 0; k < argc; k++) {
                if (EPONA_LIKELY(OV_IS_OBJ(arg_regs[k]))) {
                    box_args[1 + k] = (PyObject *)(uintptr_t)arg_regs[k].bits;
                } else {
                    box_args[1 + k] = ov_to_new_ref(&arg_regs[k]);
                    if (EPONA_UNLIKELY(!box_args[1 + k])) {
                        for (Py_ssize_t j = 0; j < k; j++)
                            if (owned_mask & (1u << j)) Py_DECREF(box_args[1 + j]);
                        return 0;
                    }
                    owned_mask |= (uint8_t)(1u << k);
                }
            }
            g_ovm_exits++;
            PyObject *res = PyObject_Vectorcall(e->func_ptr, box_args, (size_t)(argc + 1), NULL);
            if (EPONA_UNLIKELY(owned_mask)) {
                for (Py_ssize_t j = 0; j < argc; j++)
                    if (owned_mask & (1u << j)) Py_DECREF(box_args[1 + j]);
            }
            if (EPONA_UNLIKELY(!res)) return 0;
            if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, res); }
            else Py_DECREF(res);
            return 1;
        }
        if (e->kind == OVM_METH_DICT_GET && (argc == 1 || argc == 2)) {
            PyObject *key = OV_IS_OBJ(arg_regs[0])
                ? (PyObject *)(uintptr_t)arg_regs[0].bits
                : ov_to_new_ref(&arg_regs[0]);
            int own_key = !OV_IS_OBJ(arg_regs[0]);
            if (EPONA_UNLIKELY(!key)) return 0;
            PyObject *found = PyDict_GetItemWithError(recv, key);
            if (own_key) Py_DECREF(key);
            if (found) {
                if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_borrowed(out_val, found); }
                return 1;
            }
            if (EPONA_UNLIKELY(PyErr_Occurred())) return 0;
            if (out_val) {
                if (argc == 2) {
                    *out_val = (ObjVal){0, OV_NONE};
                    ov_copy(out_val, &arg_regs[1]);
                } else {
                    *out_val = (ObjVal){(uintptr_t)Py_None, OV_BORROWED};
                }
            }
            return 1;
        }
        if (e->kind == OVM_METH_PY_FALLBACK) {
            if (EPONA_LIKELY(PyWeakref_GET_OBJECT(e->func_wr) == e->func_ptr &&
                             PyFunction_GET_CODE(e->func_ptr) == (PyObject *)e->cached_code &&
                             ovm_method_unshadowed(recv, e, name))) {
                PyObject *box_args[9];
                box_args[0] = Py_NewRef(recv);
                for (Py_ssize_t k = 0; k < argc; k++) {
                    box_args[1 + k] = ov_to_new_ref(&arg_regs[k]);
                    if (!box_args[1 + k]) {
                        for (Py_ssize_t j = 0; j < 1 + k; j++) Py_DECREF(box_args[j]);
                        return 0;
                    }
                }
                g_ovm_exits++;
                PyObject *res = PyObject_Vectorcall(e->func_ptr, box_args, (size_t)(argc + 1), NULL);
                for (Py_ssize_t k = 0; k < 1 + argc; k++) Py_DECREF(box_args[k]);
                if (!res) return 0;
                if (out_val) { *out_val = (ObjVal){0, OV_NONE}; ov_set_from_steal(out_val, res); }
                else Py_DECREF(res);
                return 1;
            }
            return -1;
        }
    }
    return -1;
}

static EPONA_COLD int ovm_populate_call_ic(OvmCallIC *ic, PyObject *fn, Py_ssize_t argc) {
    if (ic->kind != OVM_CALL_EMPTY) return 0;
    if (fn == (PyObject *)&PyBool_Type && argc == 1) {
        ic->kind = OVM_CALL_BOOL;
        ic->target_ptr = fn;
        return 1;
    }
    if (fn == (PyObject *)&PyLong_Type && argc == 1) {
        ic->kind = OVM_CALL_INT;
        ic->target_ptr = fn;
        return 1;
    }
    if (Py_TYPE(fn) == &PyCFunction_Type) {
        const char *mname = ((PyCFunctionObject *)fn)->m_ml->ml_name;
        PyObject *self = PyCFunction_GET_SELF(fn);
        PyObject *mods = PyImport_GetModuleDict();
        PyObject *b_mod = lookup_is_unicode_dict(mods) ? PyDict_GetItemString(mods, "builtins") : NULL;
        PyObject *m_mod = lookup_is_unicode_dict(mods) ? PyDict_GetItemString(mods, "math") : NULL;
        if (self == b_mod && b_mod) {
            if (strcmp(mname, "isinstance") == 0) { ic->kind = OVM_CALL_ISINSTANCE; ic->target_ptr = fn; return 1; }
            if (strcmp(mname, "len") == 0) { ic->kind = OVM_CALL_LEN; ic->target_ptr = fn; return 1; }
        } else if (self == m_mod && m_mod) {
            if (strcmp(mname, "sin") == 0) { ic->kind = OVM_CALL_MATH_SIN; ic->target_ptr = fn; return 1; }
            if (strcmp(mname, "cos") == 0) { ic->kind = OVM_CALL_MATH_COS; ic->target_ptr = fn; return 1; }
            if (strcmp(mname, "sqrt") == 0) { ic->kind = OVM_CALL_MATH_SQRT; ic->target_ptr = fn; return 1; }
            if (strcmp(mname, "fabs") == 0) { ic->kind = OVM_CALL_MATH_FABS; ic->target_ptr = fn; return 1; }
        }
        return 0;
    }
    if (PyFunction_Check(fn)) {
        PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
        if (code && PyCode_Check(code) && code->co_argcount == argc &&
            code->co_kwonlyargcount == 0 && !code->co_nfreevars && !code->co_ncellvars) {
            PyObject *fwr = PyWeakref_NewRef(fn, NULL);
            PyObject *cwr = PyWeakref_NewRef((PyObject *)code, NULL);
            if (fwr && cwr) {
                ic->target_wr = fwr;
                ic->target_ptr = fn;
                ic->code_wr = cwr;
                ic->cached_code = code;
                ic->cached_globals = ((PyFunctionObject *)fn)->func_globals;
                ic->cached_builtins = ((PyFunctionObject *)fn)->func_builtins;
                ic->kind = OVM_CALL_PY_FUNC;
                return 1;
            }
            Py_XDECREF(fwr); Py_XDECREF(cwr);
            PyErr_Clear();
        }
        return 0;
    }
    if (PyType_Check(fn)) {
        PyTypeObject *cls = (PyTypeObject *)fn;
        if (argc == 0 && PyType_IsSubtype(cls, &PyList_Type) &&
            cls->tp_new == PyList_Type.tp_new && cls->tp_init == PyList_Type.tp_init &&
            cls->tp_alloc != NULL && !(cls->tp_flags & Py_TPFLAGS_IS_ABSTRACT) &&
            cls->tp_version_tag && lookup_safe_mro(cls)) {
            PyObject *twr = PyWeakref_NewRef(fn, NULL);
            if (twr) {
                ic->target_wr = twr;
                ic->target_ptr = fn;
                ic->version = cls->tp_version_tag;
                ic->kind = OVM_CALL_LIST_SUB0;
                return 1;
            }
            PyErr_Clear();
        }
        if (cls->tp_new == PyBaseObject_Type.tp_new &&
            cls->tp_alloc != NULL &&
            !(cls->tp_flags & Py_TPFLAGS_IS_ABSTRACT) &&
            cls->tp_version_tag && lookup_safe_mro(cls)) {
            ovm_ensure_strings();
            PyObject *init_fn = _PyType_Lookup(cls, g_ovm_init_str);
            if (init_fn && PyFunction_Check(init_fn)) {
                PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(init_fn);
                if (code && PyCode_Check(code) && code->co_argcount == argc + 1 &&
                    code->co_kwonlyargcount == 0 && !code->co_nfreevars && !code->co_ncellvars) {
                    PyObject *twr = PyWeakref_NewRef(fn, NULL);
                    PyObject *fwr = PyWeakref_NewRef(init_fn, NULL);
                    PyObject *cwr = PyWeakref_NewRef((PyObject *)code, NULL);
                    if (twr && fwr && cwr) {
                        ic->target_wr = twr;
                        ic->target_ptr = fn;
                        ic->init_fn_wr = fwr;
                        ic->init_fn_ptr = init_fn;
                        ic->code_wr = cwr;
                        ic->cached_code = code;
                        ic->cached_globals = ((PyFunctionObject *)init_fn)->func_globals;
                        ic->cached_builtins = ((PyFunctionObject *)init_fn)->func_builtins;
                        ic->version = cls->tp_version_tag;
                        ic->kind = OVM_CALL_TYPE_INIT;
                        return 1;
                    }
                    Py_XDECREF(twr); Py_XDECREF(fwr); Py_XDECREF(cwr);
                    PyErr_Clear();
                }
            }
        }
    }
    return 0;
}

/* Outlined cold helpers to keep ovm_exec_val small with minimal register spills */
static EPONA_COLD int ovm_binop_slow(uint8_t subop, uint8_t inplace, const ObjVal *av, const ObjVal *bv, ObjVal *dst) {
    g_ovm_binop_slow++;
    if (tls_ovm_misses < 16) tls_ovm_misses++;
    PyObject *a = ov_to_new_ref(av);
    if (!a) return 0;
    PyObject *b = ov_to_new_ref(bv);
    if (!b) { Py_DECREF(a); return 0; }
    PyObject *res = NULL;
    switch (subop) {
        case OVM_ADD:      res = inplace ? PyNumber_InPlaceAdd(a, b) : PyNumber_Add(a, b); break;
        case OVM_SUB:      res = inplace ? PyNumber_InPlaceSubtract(a, b) : PyNumber_Subtract(a, b); break;
        case OVM_MUL:      res = inplace ? PyNumber_InPlaceMultiply(a, b) : PyNumber_Multiply(a, b); break;
        case OVM_DIV:      res = inplace ? PyNumber_InPlaceTrueDivide(a, b) : PyNumber_TrueDivide(a, b); break;
        case OVM_FLOORDIV: res = inplace ? PyNumber_InPlaceFloorDivide(a, b) : PyNumber_FloorDivide(a, b); break;
        case OVM_MOD:      res = inplace ? PyNumber_InPlaceRemainder(a, b) : PyNumber_Remainder(a, b); break;
        case OVM_AND:      res = inplace ? PyNumber_InPlaceAnd(a, b) : PyNumber_And(a, b); break;
        case OVM_OR:       res = inplace ? PyNumber_InPlaceOr(a, b) : PyNumber_Or(a, b); break;
        case OVM_XOR:      res = inplace ? PyNumber_InPlaceXor(a, b) : PyNumber_Xor(a, b); break;
        case OVM_LSHIFT:   res = inplace ? PyNumber_InPlaceLshift(a, b) : PyNumber_Lshift(a, b); break;
        case OVM_RSHIFT:   res = inplace ? PyNumber_InPlaceRshift(a, b) : PyNumber_Rshift(a, b); break;
        case OVM_POW:      res = inplace ? PyNumber_InPlacePower(a, b, Py_None) : PyNumber_Power(a, b, Py_None); break;
        default: PyErr_SetString(PyExc_RuntimeError, "invalid ovm binop"); break;
    }
    Py_DECREF(a);
    Py_DECREF(b);
    if (!res) return 0;
    ov_set_from_steal(dst, res);
    return 1;
}

static EPONA_COLD int ovm_cmp_slow(uint8_t subop, const ObjVal *av, const ObjVal *bv, ObjVal *dst) {
    g_ovm_cmp_slow++;
    if (tls_ovm_misses < 16) tls_ovm_misses++;
    PyObject *a = ov_to_new_ref(av);
    if (!a) return 0;
    PyObject *b = ov_to_new_ref(bv);
    if (!b) { Py_DECREF(a); return 0; }
    int r;
    if (subop == OVM_IS) r = (a == b);
    else if (subop == OVM_IS_NOT) r = (a != b);
    else if (subop == OVM_IN) r = PySequence_Contains(b, a);
    else if (subop == OVM_NOT_IN) { r = PySequence_Contains(b, a); if (r >= 0) r = !r; }
    else {
        static const int py_ops[6] = { Py_LT, Py_LE, Py_EQ, Py_NE, Py_GT, Py_GE };
        PyObject *result = PyObject_RichCompare(a, b, py_ops[subop]);
        Py_DECREF(a);
        Py_DECREF(b);
        if (!result) return 0;
        ov_set_from_steal(dst, result);
        return 1;
    }
    Py_DECREF(a);
    Py_DECREF(b);
    if (r < 0) return 0;
    ov_set_bool(dst, r);
    return 1;
}

static EPONA_COLD int ovm_subscr_get_slow(const ObjVal *cv, const ObjVal *kv, ObjVal *dst) {
    PyObject *cont = ov_to_new_ref(cv);
    if (!cont) return 0;
    PyObject *key = ov_to_new_ref(kv);
    if (!key) { Py_DECREF(cont); return 0; }
    PyObject *res = PyObject_GetItem(cont, key);
    Py_DECREF(cont); Py_DECREF(key);
    if (!res) return 0;
    ov_set_from_steal(dst, res);
    return 1;
}

static EPONA_COLD int ovm_subscr_set_slow(const ObjVal *vv, const ObjVal *cv, const ObjVal *kv) {
    PyObject *cont = ov_to_new_ref(cv);
    if (!cont) return 0;
    PyObject *key = ov_to_new_ref(kv);
    if (!key) { Py_DECREF(cont); return 0; }
    PyObject *val = ov_to_new_ref(vv);
    if (!val) { Py_DECREF(cont); Py_DECREF(key); return 0; }
    int rc = PyObject_SetItem(cont, key, val);
    Py_DECREF(cont); Py_DECREF(key); Py_DECREF(val);
    return rc >= 0;
}

static EPONA_COLD int ovm_for_init_slow(OvmIter *it, const ObjVal *seq_v) {
    Py_CLEAR(it->obj);
    it->kind = 0;
    PyObject *seq = ov_to_new_ref(seq_v);
    if (!seq) return 0;
    if (PyList_CheckExact(seq) ||
        (PyList_Check(seq) && Py_TYPE(seq)->tp_iter == PyList_Type.tp_iter)) {
        it->kind = 1; it->obj = seq; it->cur = 0;
        return 1;
    }
    if (PyTuple_CheckExact(seq)) {
        it->kind = 2; it->obj = seq; it->cur = 0; it->stop = PyTuple_GET_SIZE(seq);
        return 1;
    }
    if (Py_TYPE(seq) == &PyRange_Type) {
        PyObject *s0 = PyObject_GetAttrString(seq, "start");
        PyObject *s1 = PyObject_GetAttrString(seq, "stop");
        PyObject *s2 = PyObject_GetAttrString(seq, "step");
        int ok = 0;
        int64_t r0 = 0, r1 = 0, r2 = 1;
        if (s0 && s1 && s2 &&
            PyLong_CheckExact(s0) && _PyLong_IsCompact((PyLongObject *)s0) &&
            PyLong_CheckExact(s1) && _PyLong_IsCompact((PyLongObject *)s1) &&
            PyLong_CheckExact(s2) && _PyLong_IsCompact((PyLongObject *)s2)) {
            r0 = _PyLong_CompactValue((PyLongObject *)s0);
            r1 = _PyLong_CompactValue((PyLongObject *)s1);
            r2 = _PyLong_CompactValue((PyLongObject *)s2);
            ok = (r2 != 0);
        }
        Py_XDECREF(s0); Py_XDECREF(s1); Py_XDECREF(s2);
        if (PyErr_Occurred()) PyErr_Clear();
        if (ok) {
            Py_DECREF(seq);
            it->kind = 3; it->cur = r0; it->stop = r1; it->step = r2;
            return 1;
        }
    }
    PyObject *pyit = PyObject_GetIter(seq);
    Py_DECREF(seq);
    if (!pyit) return 0;
    it->kind = 4; it->obj = pyit;
    return 1;
}

static EPONA_COLD int ovm_call_func_slow(
    OvmCallIC *ic, PyThreadState *ts, const ObjVal *fn_v, const ObjVal *arg_regs,
    Py_ssize_t argc, int depth, ObjVal *dst_or_null
) {
    if (OV_IS_OBJ(*fn_v)) {
        PyObject *fn = (PyObject *)(uintptr_t)fn_v->bits;
        if (ic->kind == OVM_CALL_PY_FUNC &&
            fn == ic->target_ptr &&
            PyWeakref_GET_OBJECT(ic->target_wr) == fn &&
            PyFunction_GET_CODE(fn) == (PyObject *)ic->cached_code) {
            PyObject *argv[8];
            for (Py_ssize_t k = 0; k < argc; k++) {
                argv[k] = ov_to_new_ref(&arg_regs[k]);
                if (!argv[k]) { for (Py_ssize_t j = 0; j < k; j++) Py_DECREF(argv[j]); return 0; }
            }
            PyObject *lib_ref = NULL;
            ObjPlan *callee = ovm_get_or_compile_plan(
                (PyFunctionObject *)fn, argv, argc, &ic->tried_compile, &lib_ref);
            if (callee && lib_ref && depth < OVM_MAX_DEPTH &&
                !epona_tracing_active(ts) &&
                !epona_monitoring_active(ts, ic->cached_code) &&
                epona_c_stack_has_headroom(ts)) {
                ic->cached_plan = callee;
                ic->cached_cap = lib_ref;
                ic->cached_globals = ((PyFunctionObject *)fn)->func_globals;
                ic->cached_builtins = ((PyFunctionObject *)fn)->func_builtins;
                ic->cached_epoch = g_ovm_plan_epoch;
                ObjVal vargs[8];
                for (Py_ssize_t k = 0; k < argc; k++) {
                    ObjVal av = arg_regs[k];
                    if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                    vargs[k] = av;
                }
                ObjVal rv;
                ObjVal *rv_ptr = dst_or_null ? &rv : NULL;
                int ok = ovm_exec_val(callee, ts, vargs, argc,
                                      ic->cached_globals, ic->cached_builtins,
                                      depth + 1, rv_ptr);
                if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                Py_DECREF(lib_ref);
                for (Py_ssize_t k = 0; k < argc; k++) Py_DECREF(argv[k]);
                if (!ok) return 0;
                if (dst_or_null) ov_move_steal(dst_or_null, &rv);
                return 1;
            }
            Py_XDECREF(lib_ref);
            g_ovm_exits++;
            PyObject *res = PyObject_Vectorcall(fn, argv, (size_t)argc, NULL);
            for (Py_ssize_t k = 0; k < argc; k++) Py_DECREF(argv[k]);
            if (!res) return 0;
            if (dst_or_null) ov_set_from_steal(dst_or_null, res);
            else Py_DECREF(res);
            return 1;
        }
        if (ic->kind == OVM_CALL_TYPE_INIT &&
            fn == ic->target_ptr &&
            ((PyTypeObject *)fn)->tp_version_tag == ic->version &&
            ic->version != 0 &&
            PyWeakref_GET_OBJECT(ic->init_fn_wr) == ic->init_fn_ptr &&
            PyFunction_GET_CODE(ic->init_fn_ptr) == (PyObject *)ic->cached_code) {
            PyTypeObject *cls = (PyTypeObject *)fn;
            PyObject *inst = cls->tp_alloc(cls, 0);
            if (!inst) return 0;
            PyObject *argv[9];
            argv[0] = inst;
            for (Py_ssize_t k = 0; k < argc; k++) {
                argv[1 + k] = ov_to_new_ref(&arg_regs[k]);
                if (!argv[1 + k]) { for (Py_ssize_t j = 0; j < 1 + k; j++) Py_DECREF(argv[j]); return 0; }
            }
            PyObject *lib_ref = NULL;
            ObjPlan *init_plan = ovm_get_or_compile_plan(
                (PyFunctionObject *)ic->init_fn_ptr, argv, argc + 1,
                &ic->tried_compile, &lib_ref);
            if (init_plan && lib_ref && depth < OVM_MAX_DEPTH &&
                !epona_tracing_active(ts) &&
                !epona_monitoring_active(ts, ic->cached_code) &&
                epona_c_stack_has_headroom(ts)) {
                ic->cached_plan = init_plan;
                ic->cached_cap = lib_ref;
                ic->cached_globals = ((PyFunctionObject *)ic->init_fn_ptr)->func_globals;
                ic->cached_builtins = ((PyFunctionObject *)ic->init_fn_ptr)->func_builtins;
                ic->cached_epoch = g_ovm_plan_epoch;
                ObjVal vargs[9];
                vargs[0] = (ObjVal){(uintptr_t)inst, OV_BORROWED};
                for (Py_ssize_t k = 0; k < argc; k++) {
                    ObjVal av = arg_regs[k];
                    if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                    vargs[1 + k] = av;
                }
                ObjVal irv;
                int ok = ovm_exec_val(init_plan, ts, vargs, argc + 1,
                                      ic->cached_globals, ic->cached_builtins,
                                      depth + 1, &irv);
                if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                Py_DECREF(lib_ref);
                for (Py_ssize_t k = 1; k < 1 + argc; k++) Py_DECREF(argv[k]);
                if (!ok) { Py_DECREF(inst); return 0; }
                if (!OV_IS_OBJ(irv) || (PyObject *)(uintptr_t)irv.bits != Py_None) {
                    if (irv.tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)irv.bits);
                    Py_DECREF(inst);
                    PyErr_SetString(PyExc_TypeError, "__init__() should return None");
                    return 0;
                }
                if (irv.tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)irv.bits);
                if (dst_or_null) ov_set_obj_steal(dst_or_null, inst);
                else Py_DECREF(inst);
                return 1;
            }
            Py_XDECREF(lib_ref);
            g_ovm_exits++;
            PyObject *ires = PyObject_Vectorcall(ic->init_fn_ptr, argv, (size_t)(argc + 1), NULL);
            for (Py_ssize_t k = 1; k < 1 + argc; k++) Py_DECREF(argv[k]);
            if (!ires) { Py_DECREF(inst); return 0; }
            if (ires != Py_None) {
                Py_DECREF(ires); Py_DECREF(inst);
                PyErr_SetString(PyExc_TypeError, "__init__() should return None");
                return 0;
            }
            Py_DECREF(ires);
            if (dst_or_null) ov_set_obj_steal(dst_or_null, inst);
            else Py_DECREF(inst);
            return 1;
        }
    }
    g_ovm_call_slow++;
    PyObject *fn_obj = ov_to_new_ref(fn_v);
    if (!fn_obj) return 0;
    PyObject *argv[8];
    for (Py_ssize_t k = 0; k < argc; k++) {
        argv[k] = ov_to_new_ref(&arg_regs[k]);
        if (!argv[k]) {
            for (Py_ssize_t j = 0; j < k; j++) Py_DECREF(argv[j]);
            Py_DECREF(fn_obj);
            return 0;
        }
    }
    g_ovm_exits++;
    PyObject *res = PyObject_Vectorcall(fn_obj, argv, (size_t)argc, NULL);
    for (Py_ssize_t k = 0; k < argc; k++) Py_DECREF(argv[k]);
    Py_DECREF(fn_obj);
    if (!res) return 0;
    if (dst_or_null) ov_set_from_steal(dst_or_null, res);
    else Py_DECREF(res);
    return 1;
}

static EPONA_COLD int ovm_build_seq_slow(int is_tuple, const ObjVal *base, Py_ssize_t cnt, ObjVal *dst) {
    PyObject *seq = is_tuple ? PyTuple_New(cnt) : PyList_New(cnt);
    if (!seq) return 0;
    for (Py_ssize_t k = 0; k < cnt; k++) {
        PyObject *el = ov_to_new_ref(&base[k]);
        if (!el) { Py_DECREF(seq); return 0; }
        if (is_tuple) PyTuple_SET_ITEM(seq, k, el);
        else PyList_SET_ITEM(seq, k, el);
    }
    ov_set_obj_steal(dst, seq);
    return 1;
}

static EPONA_COLD int ovm_build_const_map_slow(const ObjVal *kv, const ObjVal *vals, Py_ssize_t cnt, ObjVal *dst) {
    PyObject *keys = OV_IS_OBJ(*kv) ? (PyObject *)(uintptr_t)kv->bits : NULL;
    if (!keys || !PyTuple_CheckExact(keys) || PyTuple_GET_SIZE(keys) != cnt) {
        PyErr_SetString(PyExc_SystemError, "invalid BUILD_CONST_KEY_MAP keys");
        return 0;
    }
    PyObject *d = _PyDict_NewPresized(cnt);
    if (!d) return 0;
    for (Py_ssize_t k = 0; k < cnt; k++) {
        PyObject *val = ov_to_new_ref(&vals[k]);
        if (!val) { Py_DECREF(d); return 0; }
        int rc = PyDict_SetItem(d, PyTuple_GET_ITEM(keys, k), val);
        Py_DECREF(val);
        if (rc < 0) { Py_DECREF(d); return 0; }
    }
    ov_set_obj_steal(dst, d);
    return 1;
}

static EPONA_COLD int ovm_slice_slow(const ObjVal *sv, const ObjVal *lov, const ObjVal *hiv, ObjVal *dst) {
    PyObject *seq = ov_to_new_ref(sv);
    if (!seq) return 0;
    PyObject *lo = ov_to_new_ref(lov);
    if (!lo) { Py_DECREF(seq); return 0; }
    PyObject *hi = ov_to_new_ref(hiv);
    if (!hi) { Py_DECREF(seq); Py_DECREF(lo); return 0; }
    PyObject *sl = PySlice_New(lo, hi, NULL);
    Py_DECREF(lo); Py_DECREF(hi);
    if (!sl) { Py_DECREF(seq); return 0; }
    PyObject *res = PyObject_GetItem(seq, sl);
    Py_DECREF(sl); Py_DECREF(seq);
    if (!res) return 0;
    ov_set_from_steal(dst, res);
    return 1;
}

static EPONA_COLD int ovm_unpack_slow(const ObjVal *sv, ObjVal *dst, Py_ssize_t cnt) {
    PyObject *seq = ov_to_new_ref(sv);
    if (!seq) return 0;
    if (PyTuple_CheckExact(seq) && PyTuple_GET_SIZE(seq) == cnt) {
        for (Py_ssize_t k = 0; k < cnt; k++) ov_set_from_borrowed(&dst[k], PyTuple_GET_ITEM(seq, k));
        Py_DECREF(seq);
        return 1;
    }
    if (PyList_CheckExact(seq) && PyList_GET_SIZE(seq) == cnt) {
        for (Py_ssize_t k = 0; k < cnt; k++) ov_set_from_borrowed(&dst[k], PyList_GET_ITEM(seq, k));
        Py_DECREF(seq);
        return 1;
    }
    PyObject *fast = PySequence_Fast(seq, "cannot unpack non-iterable object");
    Py_DECREF(seq);
    if (!fast) return 0;
    if (PySequence_Fast_GET_SIZE(fast) != cnt) {
        Py_DECREF(fast);
        PyErr_Format(PyExc_ValueError, "wrong number of values to unpack (expected %zd)", cnt);
        return 0;
    }
    for (Py_ssize_t k = 0; k < cnt; k++) ov_set_from_borrowed(&dst[k], PySequence_Fast_GET_ITEM(fast, k));
    Py_DECREF(fast);
    return 1;
}

static int ovm_exec_val(ObjPlan *plan, PyThreadState *ts, const ObjVal *vargs, Py_ssize_t nargs,
                        PyObject *globals, PyObject *builtins, int depth, ObjVal *out_val) {
    uint8_t nregs = plan->nregs;
    uint8_t niters = plan->niters;
    ObjVal *regs;
    OvmIter *iters = NULL;
    uint8_t used_tls = 0;
    uint8_t used_itls = 0;
    if (EPONA_LIKELY(tls_ovm_sp + nregs <= OVM_REG_STACK_CAP)) {
        regs = &tls_ovm_regs[tls_ovm_sp];
        tls_ovm_sp += nregs;
        used_tls = 1;
    } else {
        regs = PyMem_Malloc((size_t)nregs * sizeof(ObjVal));
        if (!regs) { PyErr_NoMemory(); return 0; }
    }
    if (EPONA_UNLIKELY(niters > 0)) {
        if (EPONA_LIKELY(tls_ovm_isp + niters <= 256)) {
            iters = &tls_ovm_iters[tls_ovm_isp];
            tls_ovm_isp += niters;
            used_itls = 1;
        } else {
            iters = PyMem_Malloc((size_t)niters * sizeof(OvmIter));
            if (!iters) {
                if (used_tls) tls_ovm_sp -= nregs; else PyMem_Free(regs);
                PyErr_NoMemory();
                return 0;
            }
        }
        for (uint8_t i = 0; i < niters; i++) { iters[i].kind = 0; iters[i].obj = NULL; }
    }
    for (Py_ssize_t i = 0; i < nargs; i++) regs[i] = vargs[i];
    for (uint8_t i = (uint8_t)nargs; i < nregs; i++) { regs[i].tag = OV_NONE; regs[i].bits = 0; }

    const ObjOp *ops = plan->ops;
    const ObjOp *ip = ops;
    const ObjOp *end = ops + plan->nops;
    const int env_ok = (globals == plan->expected_globals && builtins == plan->builtins);
    ObjOp ins;

#if (defined(__GNUC__) || defined(__clang__)) && !defined(EPONA_PORTABLE_OVM)
#define OVM_THREADED 1
    static const void * const dispatch[35] = {
        &&L_INVALID,
        &&L_LOAD_CONST,
        &&L_LOAD_GLOBAL,
        &&L_MOV,
        &&L_LOAD_ATTR,
        &&L_STORE_ATTR,
        &&L_SUBSCR_GET,
        &&L_SUBSCR_SET,
        &&L_BINOP,
        &&L_UNARY,
        &&L_CMP,
        &&L_JMP,
        &&L_JMP_FALSE,
        &&L_JMP_TRUE,
        &&L_JMP_NONE,
        &&L_JMP_NOT_NONE,
        &&L_CALL_METHOD,
        &&L_CALL_FUNC,
        &&L_FOR_INIT,
        &&L_FOR_NEXT,
        &&L_BUILD_LIST,
        &&L_BUILD_TUPLE,
        &&L_SLICE,
        &&L_RETURN,
        &&L_RAISE_ASSERT,
        &&L_RAISE,
        &&L_UNPACK,
        &&L_STORE_GLOBAL,
        &&L_BUILD_MAP,
        &&L_MAP_ADD,
        &&L_LIST_APPEND,
        &&L_BUILD_CONST_KEY_MAP,
        &&L_LOAD_GLOBAL_ATTR,
        &&L_GUARD_METHOD,
        &&L_LOAD_DEREF,
    };
#define OVM_NEXT() do { if (EPONA_UNLIKELY(ip >= end)) goto falloff; ins = *ip++; goto *dispatch[ins.op]; } while (0)
#define OVM_CASE(lbl, name) lbl:
    OVM_NEXT();
#else
#define OVM_THREADED 0
/* Also leave nested arithmetic switches. A plain break would only exit
   the innermost switch and overwrite boolean results with integers. */
#define OVM_NEXT() goto ovm_next
#define OVM_CASE(lbl, name) case name:
ovm_next:
    while (ip < end) {
        ins = *ip++;
        switch (ins.op) {
#endif
        OVM_CASE(L_LOAD_CONST, OVM_LOAD_CONST) {
            ObjVal *d = &regs[ins.dst];
            if (EPONA_UNLIKELY(d->tag == OV_OBJ)) {
                PyObject *old = (PyObject *)(uintptr_t)d->bits;
                *d = plan->const_vals[ins.aux];
                Py_DECREF(old);
            } else {
                *d = plan->const_vals[ins.aux];
            }
            OVM_NEXT();
        }
        OVM_CASE(L_LOAD_DEREF, OVM_LOAD_DEREF) {
            PyObject *cl = tls_ovm_top_closure;
            if (EPONA_UNLIKELY(depth != 0 || !cl || ins.a >= PyTuple_GET_SIZE(cl))) {
                PyErr_SetString(PyExc_RuntimeError, "invalid closure cell");
                goto error;
            }
            PyObject *v = PyCell_GET(PyTuple_GET_ITEM(cl, ins.a));
            if (EPONA_UNLIKELY(!v)) {
                PyErr_SetString(PyExc_NameError, "cannot access free variable where it is not associated with a value in enclosing scope");
                goto error;
            }
            ov_set_from_borrowed(&regs[ins.dst], v);
            OVM_NEXT();
        }
        OVM_CASE(L_LOAD_GLOBAL, OVM_LOAD_GLOBAL) {
            if (EPONA_UNLIKELY(!ovm_refresh_globals(plan, globals, builtins))) goto error;
            PyObject *v = plan->globals_cache[ins.aux];
            if (EPONA_UNLIKELY(!v)) {
                PyErr_Format(PyExc_NameError, "name %R is not defined",
                             PyTuple_GET_ITEM(plan->global_names, ins.aux));
                goto error;
            }
            ov_set_from_borrowed(&regs[ins.dst], v);
            OVM_NEXT();
        }
        OVM_CASE(L_LOAD_GLOBAL_ATTR, OVM_LOAD_GLOBAL_ATTR) {
            OvmAttrIC *ic = &plan->attr_ics[ins.extra];
            const OvmAttrEntry *e = &ic->entries[0];
            uint8_t gidx = (uint8_t)(ins.aux & 0xFF);
            if (EPONA_LIKELY(env_ok && plan->cache_valid && ic->count > 0 &&
                             e->kind == OVM_ATTR_TYPE_CONST &&
                             (!plan->globals_epoch || plan->globals_epoch->epoch == plan->cached_globals_epoch) &&
                             (!plan->builtins_epoch || plan->builtins_epoch->epoch == plan->cached_builtins_epoch) &&
                             plan->globals_cache[gidx] == e->type_ptr &&
                             ((PyTypeObject *)e->type_ptr)->tp_version_tag == e->version &&
                             e->version != 0)) {
                if (EPONA_LIKELY(e->const_unboxed)) {
                    ov_move_steal(&regs[ins.dst], &e->const_ov);
                } else {
                    ov_set_obj_newref(&regs[ins.dst], e->const_val);
                }
                OVM_NEXT();
            }
            if (EPONA_UNLIKELY(!ovm_load_global_attr_slow(plan, ic, globals, builtins, gidx,
                                                          (uint8_t)(ins.aux >> 8), &regs[ins.dst])))
                goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_GUARD_METHOD, OVM_GUARD_METHOD) {
            if (EPONA_UNLIKELY(!ovm_inline_guard_hit(&plan->inline_guards[ins.extra], &regs[ins.dst]))) {
                ip = ops + ins.aux;
            }
            OVM_NEXT();
        }
        OVM_CASE(L_STORE_GLOBAL, OVM_STORE_GLOBAL) {
            PyObject *v = ov_to_new_ref(&regs[ins.a]);
            if (EPONA_UNLIKELY(!v)) goto error;
            int rc = PyDict_SetItem(globals, PyTuple_GET_ITEM(plan->global_names, ins.aux), v);
            Py_DECREF(v);
            if (EPONA_UNLIKELY(rc < 0)) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_MOV, OVM_MOV) {
            ov_copy(&regs[ins.dst], &regs[ins.a]);
            OVM_NEXT();
        }
        OVM_CASE(L_LOAD_ATTR, OVM_LOAD_ATTR) {
            PyObject *name = PyTuple_GET_ITEM(plan->names, ins.aux);
            if (EPONA_UNLIKELY(!ovm_load_attr(&plan->attr_ics[ins.extra], &regs[ins.a], name, &regs[ins.dst])))
                goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_STORE_ATTR, OVM_STORE_ATTR) {
            PyObject *name = PyTuple_GET_ITEM(plan->names, ins.aux);
            if (EPONA_UNLIKELY(!ovm_store_attr(&plan->store_ics[ins.extra], &regs[ins.a], name, &regs[ins.b])))
                goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_SUBSCR_GET, OVM_SUBSCR_GET) {
            if (EPONA_LIKELY(OV_IS_OBJ(regs[ins.a]))) {
                PyObject *cont = (PyObject *)(uintptr_t)regs[ins.a].bits;
                if (PyList_CheckExact(cont)) {
                    int64_t idx;
                    if (EPONA_LIKELY(ov_as_i64(&regs[ins.b], &idx))) {
                        Py_ssize_t sz = PyList_GET_SIZE(cont);
                        if (idx < 0) idx += sz;
                        if (EPONA_LIKELY(idx >= 0 && idx < sz)) {
                            ov_set_from_borrowed(&regs[ins.dst], PyList_GET_ITEM(cont, idx));
                            OVM_NEXT();
                        }
                    }
                } else if (PyTuple_CheckExact(cont)) {
                    int64_t idx;
                    if (EPONA_LIKELY(ov_as_i64(&regs[ins.b], &idx))) {
                        Py_ssize_t sz = PyTuple_GET_SIZE(cont);
                        if (idx < 0) idx += sz;
                        if (EPONA_LIKELY(idx >= 0 && idx < sz)) {
                            ov_set_from_borrowed(&regs[ins.dst], PyTuple_GET_ITEM(cont, idx));
                            OVM_NEXT();
                        }
                    }
                } else if (PyBytes_CheckExact(cont)) {
                    int64_t idx;
                    if (EPONA_LIKELY(ov_as_i64(&regs[ins.b], &idx))) {
                        Py_ssize_t sz = PyBytes_GET_SIZE(cont);
                        if (idx < 0) idx += sz;
                        if (EPONA_LIKELY(idx >= 0 && idx < sz)) {
                            uint8_t byte_val = (uint8_t)PyBytes_AS_STRING(cont)[idx];
                            if (!ov_publish_i64(regs, ins.dst, ip, end, (int64_t)byte_val)) goto error;
                            OVM_NEXT();
                        }
                    }
                } else if (PyDict_CheckExact(cont) && OV_IS_OBJ(regs[ins.b])) {
                    PyObject *k = (PyObject *)(uintptr_t)regs[ins.b].bits;
                    PyObject *v = PyDict_GetItemWithError(cont, k);
                    if (EPONA_LIKELY(v != NULL)) {
                        ov_set_from_borrowed(&regs[ins.dst], v);
                        OVM_NEXT();
                    }
                    if (PyErr_Occurred()) goto error;
                }
            }
            if (!ovm_subscr_get_slow(&regs[ins.a], &regs[ins.b], &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_SUBSCR_SET, OVM_SUBSCR_SET) {
            if (EPONA_LIKELY(OV_IS_OBJ(regs[ins.a]))) {
                PyObject *cont = (PyObject *)(uintptr_t)regs[ins.a].bits;
                if (PyList_CheckExact(cont)) {
                    int64_t idx;
                    if (EPONA_LIKELY(ov_as_i64(&regs[ins.b], &idx))) {
                        Py_ssize_t sz = PyList_GET_SIZE(cont);
                        if (idx < 0) idx += sz;
                        if (EPONA_LIKELY(idx >= 0 && idx < sz)) {
                            PyObject *val = ov_to_new_ref(&regs[ins.dst]);
                            if (!val) goto error;
                            PyObject *old = PyList_GET_ITEM(cont, idx);
                            PyList_SET_ITEM(cont, idx, val);
                            Py_XDECREF(old);
                            OVM_NEXT();
                        }
                    }
                } else if (PyDict_CheckExact(cont) && OV_IS_OBJ(regs[ins.b])) {
                    PyObject *k = (PyObject *)(uintptr_t)regs[ins.b].bits;
                    PyObject *val = ov_to_new_ref(&regs[ins.dst]);
                    if (!val) goto error;
                    int rc = PyDict_SetItem(cont, k, val);
                    Py_DECREF(val);
                    if (rc < 0) goto error;
                    OVM_NEXT();
                }
            }
            if (!ovm_subscr_set_slow(&regs[ins.dst], &regs[ins.a], &regs[ins.b])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_BINOP, OVM_BINOP) {
            const ObjVal *av = &regs[ins.a];
            const ObjVal *bv = &regs[ins.b];
            uint8_t sub = (uint8_t)ins.aux;
            if (ov_is_exact_float(av) || ov_is_exact_float(bv)) {
                double fa, fb;
                if (EPONA_LIKELY(ov_as_f64(av, &fa) && ov_as_f64(bv, &fb))) {
                    double out;
                    int ok = 1;
                    switch (sub) {
                        case OVM_ADD: out = fa + fb; break;
                        case OVM_SUB: out = fa - fb; break;
                        case OVM_MUL: out = fa * fb; break;
                        case OVM_DIV: if (EPONA_UNLIKELY(fb == 0.0)) ok = 0; else out = fa / fb; break;
                        default: ok = 0; break;
                    }
                    if (EPONA_LIKELY(ok)) { if (!ov_publish_f64(regs, ins.dst, ip, end, out)) goto error; OVM_NEXT(); }
                }
            } else {
                int64_t ia, ib, ir = 0;
                if (EPONA_LIKELY(ov_as_i64(av, &ia) && ov_as_i64(bv, &ib))) {
                    int ok = 1;
                    switch (sub) {
#if OVM_THREADED
                        case OVM_ADD: ok = !__builtin_add_overflow(ia, ib, &ir); break;
                        case OVM_SUB: ok = !__builtin_sub_overflow(ia, ib, &ir); break;
                        case OVM_MUL: ok = !__builtin_mul_overflow(ia, ib, &ir); break;
#endif
                        /* Without checked intrinsics, default delegates add,
                           subtract and multiply to Python at this instruction. */
                        case OVM_FLOORDIV: ok = ovm_i64_floordiv(ia, ib, &ir); break;
                        case OVM_MOD: ok = ovm_i64_mod(ia, ib, &ir); break;
                        case OVM_AND: case OVM_OR: case OVM_XOR:
                            ir = sub == OVM_AND ? ia & ib : sub == OVM_OR ? ia | ib : ia ^ ib;
                            if (av->tag == OV_BOOL && bv->tag == OV_BOOL) {
                                ov_set_bool(&regs[ins.dst], (int)ir);
                                OVM_NEXT();
                            }
                            break;
                        case OVM_RSHIFT: if (ib >= 0 && ib < 63) ir = ia >> ib; else ok = 0; break;
                        case OVM_LSHIFT:
                            if (ib >= 0 && ib < 32 && ia >= -(1LL << 30) && ia <= (1LL << 30)) ir = ia * (INT64_C(1) << ib);
                            else ok = 0;
                            break;
                        default: ok = 0; break;
                    }
                    if (EPONA_LIKELY(ok)) { if (!ov_publish_i64(regs, ins.dst, ip, end, ir)) goto error; OVM_NEXT(); }
                }
            }
            if (!ovm_binop_slow(sub, (uint8_t)ins.extra, av, bv, &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_UNARY, OVM_UNARY) {
            const ObjVal *sv = &regs[ins.a];
            if (ins.aux == OVM_NOT) {
                int t = ov_is_truthy(sv);
                if (EPONA_UNLIKELY(t < 0)) goto error;
                ov_set_bool(&regs[ins.dst], !t);
                OVM_NEXT();
            }
            if (ins.aux == OVM_NEG) {
                if (ov_is_exact_float(sv)) {
                    double d;
                    if (ov_as_f64(sv, &d)) { if (!ov_publish_f64(regs, ins.dst, ip, end, -d)) goto error; OVM_NEXT(); }
                } else {
                    int64_t iv;
                    if (ov_as_i64(sv, &iv) && iv != INT64_MIN) { if (!ov_publish_i64(regs, ins.dst, ip, end, -iv)) goto error; OVM_NEXT(); }
                }
            } else if (ins.aux == OVM_INVERT) {
                int64_t iv;
                if (ov_as_i64(sv, &iv)) { if (!ov_publish_i64(regs, ins.dst, ip, end, ~iv)) goto error; OVM_NEXT(); }
            }
            PyObject *o = ov_to_new_ref(sv);
            if (!o) goto error;
            PyObject *res = (ins.aux == OVM_NEG) ? PyNumber_Negative(o)
                          : (ins.aux == OVM_POS) ? PyNumber_Positive(o)
                          : (ins.aux == OVM_INVERT) ? PyNumber_Invert(o)
                          : PyBool_FromLong(PyObject_IsTrue(o));
            Py_DECREF(o);
            if (!res) goto error;
            ov_set_from_steal(&regs[ins.dst], res);
            OVM_NEXT();
        }
        OVM_CASE(L_CMP, OVM_CMP) {
            const ObjVal *av = &regs[ins.a];
            const ObjVal *bv = &regs[ins.b];
            uint8_t sub = (uint8_t)ins.aux;
            if (sub <= OVM_GE) {
                if (av->tag == OV_I64 && bv->tag == OV_I64) {
                    int64_t ia = (int64_t)av->bits, ib = (int64_t)bv->bits;
                    int r = (sub == OVM_LT) ? (ia < ib) : (sub == OVM_LE) ? (ia <= ib)
                          : (sub == OVM_EQ) ? (ia == ib) : (sub == OVM_NE) ? (ia != ib)
                          : (sub == OVM_GT) ? (ia > ib) : (ia >= ib);
                    ov_set_bool(&regs[ins.dst], r);
                    OVM_NEXT();
                }
                if (av->tag == OV_F64 && bv->tag == OV_F64) {
                    double fa, fb;
                    memcpy(&fa, &av->bits, sizeof(fa));
                    memcpy(&fb, &bv->bits, sizeof(fb));
                    int r = (sub == OVM_LT) ? (fa < fb) : (sub == OVM_LE) ? (fa <= fb)
                          : (sub == OVM_EQ) ? (fa == fb) : (sub == OVM_NE) ? (fa != fb)
                          : (sub == OVM_GT) ? (fa > fb) : (fa >= fb);
                    ov_set_bool(&regs[ins.dst], r);
                    OVM_NEXT();
                }
                if ((sub == OVM_EQ || sub == OVM_NE) && OV_IS_OBJ(*av) && OV_IS_OBJ(*bv)) {
                    PyObject *oa = (PyObject *)(uintptr_t)av->bits;
                    PyObject *ob = (PyObject *)(uintptr_t)bv->bits;
                    if ((oa == Py_None || Py_TYPE(oa)->tp_richcompare == PyBaseObject_Type.tp_richcompare) &&
                        (ob == Py_None || Py_TYPE(ob)->tp_richcompare == PyBaseObject_Type.tp_richcompare)) {
                        ov_set_bool(&regs[ins.dst], (sub == OVM_EQ) ? (oa == ob) : (oa != ob));
                        OVM_NEXT();
                    }
                }
                if (ov_is_exact_float(av) || ov_is_exact_float(bv)) {
                    double fa, fb;
                    if (ov_is_exact_float(av) && ov_is_exact_float(bv) &&
                        ov_as_f64(av, &fa) && ov_as_f64(bv, &fb)) {
                        int r = (sub == OVM_LT) ? (fa < fb) : (sub == OVM_LE) ? (fa <= fb)
                              : (sub == OVM_EQ) ? (fa == fb) : (sub == OVM_NE) ? (fa != fb)
                              : (sub == OVM_GT) ? (fa > fb) : (fa >= fb);
                        ov_set_bool(&regs[ins.dst], r);
                        OVM_NEXT();
                    }
                } else {
                    int64_t ia, ib;
                    if (ov_as_i64(av, &ia) && ov_as_i64(bv, &ib)) {
                        int r = (sub == OVM_LT) ? (ia < ib) : (sub == OVM_LE) ? (ia <= ib)
                              : (sub == OVM_EQ) ? (ia == ib) : (sub == OVM_NE) ? (ia != ib)
                              : (sub == OVM_GT) ? (ia > ib) : (ia >= ib);
                        ov_set_bool(&regs[ins.dst], r);
                        OVM_NEXT();
                    }
                    if ((sub == OVM_EQ || sub == OVM_NE) && OV_IS_OBJ(*av) && OV_IS_OBJ(*bv)) {
                        PyObject *oa = (PyObject *)(uintptr_t)av->bits;
                        PyObject *ob = (PyObject *)(uintptr_t)bv->bits;
                        if (PyUnicode_CheckExact(oa) && PyUnicode_CheckExact(ob)) {
                            int eq = (oa == ob) || (PyUnicode_GET_LENGTH(oa) == PyUnicode_GET_LENGTH(ob) &&
                                                    PyUnicode_Compare(oa, ob) == 0);
                            ov_set_bool(&regs[ins.dst], (sub == OVM_EQ) ? eq : !eq);
                            OVM_NEXT();
                        }
                    }
                }
            } else if (sub == OVM_IS || sub == OVM_IS_NOT) {
                int eq;
                if (OV_IS_OBJ(*av) && OV_IS_OBJ(*bv)) eq = (av->bits == bv->bits);
                else if (av->tag == OV_BOOL && bv->tag == OV_BOOL) eq = (av->bits == bv->bits);
                else if (av->tag == OV_BOOL && OV_IS_OBJ(*bv))
                    eq = ((PyObject *)(uintptr_t)bv->bits == (av->bits ? Py_True : Py_False));
                else if (bv->tag == OV_BOOL && OV_IS_OBJ(*av))
                    eq = ((PyObject *)(uintptr_t)av->bits == (bv->bits ? Py_True : Py_False));
                else if (av->tag == OV_F64 || bv->tag == OV_F64) eq = 0;
                else {
                    if (!ovm_cmp_slow(sub, av, bv, &regs[ins.dst])) goto error;
                    OVM_NEXT();
                }
                ov_set_bool(&regs[ins.dst], (sub == OVM_IS) ? eq : !eq);
                OVM_NEXT();
            }
            if (!ovm_cmp_slow(sub, av, bv, &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_JMP, OVM_JMP) {
            ip = ops + ins.aux;
            OVM_NEXT();
        }
        OVM_CASE(L_JMP_FALSE, OVM_JMP_FALSE) {
            int t = ov_is_truthy(&regs[ins.a]);
            if (EPONA_UNLIKELY(t < 0)) goto error;
            if (!t) ip = ops + ins.aux;
            OVM_NEXT();
        }
        OVM_CASE(L_JMP_TRUE, OVM_JMP_TRUE) {
            int t = ov_is_truthy(&regs[ins.a]);
            if (EPONA_UNLIKELY(t < 0)) goto error;
            if (t) ip = ops + ins.aux;
            OVM_NEXT();
        }
        OVM_CASE(L_JMP_NONE, OVM_JMP_NONE) {
            if (OV_IS_OBJ(regs[ins.a]) && (PyObject *)(uintptr_t)regs[ins.a].bits == Py_None)
                ip = ops + ins.aux;
            OVM_NEXT();
        }
        OVM_CASE(L_JMP_NOT_NONE, OVM_JMP_NOT_NONE) {
            if (!(OV_IS_OBJ(regs[ins.a]) && (PyObject *)(uintptr_t)regs[ins.a].bits == Py_None))
                ip = ops + ins.aux;
            OVM_NEXT();
        }
        OVM_CASE(L_CALL_METHOD, OVM_CALL_METHOD) {
            Py_ssize_t argc = ins.aux & 0xFF;
            PyObject *name = PyTuple_GET_ITEM(plan->names, ins.aux >> 8);
            OvmMethodIC *ic = &plan->method_ics[ins.extra];
            ObjVal rv;
            ObjVal *rv_ptr = (ins.dst != 255) ? &rv : NULL;
            if (EPONA_LIKELY(OV_IS_OBJ(regs[ins.a]))) {
                PyObject *recv = (PyObject *)(uintptr_t)regs[ins.a].bits;
                PyTypeObject *type = Py_TYPE(recv);
                uint8_t n = ic->count;
                int rc = -1;
                if (EPONA_LIKELY(n > 0)) {
                    rc = ovm_try_method_entry(&ic->entries[0], ts, recv, type, name,
                                              &regs[ins.b], argc, depth, rv_ptr);
                    if (EPONA_UNLIKELY(rc < 0)) {
                        for (uint8_t i = 1; i < n; i++) {
                            rc = ovm_try_method_entry(&ic->entries[i], ts, recv, type, name,
                                                      &regs[ins.b], argc, depth, rv_ptr);
                            if (rc >= 0) {
                                OvmMethodEntry tmp = ic->entries[0];
                                ic->entries[0] = ic->entries[i];
                                ic->entries[i] = tmp;
                                break;
                            }
                        }
                    }
                }
                if (EPONA_UNLIKELY(rc < 0)) {
                    rc = ovm_call_method_miss(ic, ts, recv, name, &regs[ins.b], argc, depth, rv_ptr);
                }
                if (EPONA_UNLIKELY(!rc)) goto error;
                if (rv_ptr) ov_move_steal(&regs[ins.dst], &rv);
                OVM_NEXT();
            }
            PyObject *recv = ov_to_new_ref(&regs[ins.a]);
            if (!recv) goto error;
            int rc = ovm_call_method_miss(ic, ts, recv, name, &regs[ins.b], argc, depth, rv_ptr);
            Py_DECREF(recv);
            if (!rc) goto error;
            if (rv_ptr) ov_move_steal(&regs[ins.dst], &rv);
            OVM_NEXT();
        }
        OVM_CASE(L_CALL_FUNC, OVM_CALL_FUNC) {
            Py_ssize_t argc = ins.aux;
            OvmCallIC *ic = &plan->call_ics[ins.extra];
            if (EPONA_LIKELY(OV_IS_OBJ(regs[ins.a]))) {
                PyObject *fn = (PyObject *)(uintptr_t)regs[ins.a].bits;
                if (EPONA_UNLIKELY(ic->kind == OVM_CALL_EMPTY)) ovm_populate_call_ic(ic, fn, argc);
                if (ic->kind >= OVM_CALL_MATH_SIN && ic->kind <= OVM_CALL_MATH_FABS &&
                    fn == ic->target_ptr && argc == 1) {
                    double x;
                    if (EPONA_LIKELY(ov_as_f64(&regs[ins.b], &x))) {
                        if (isfinite(x) && (ic->kind != OVM_CALL_MATH_SQRT || x >= 0.0)) {
                            double y = (ic->kind == OVM_CALL_MATH_SIN) ? sin(x)
                                     : (ic->kind == OVM_CALL_MATH_COS) ? cos(x)
                                     : (ic->kind == OVM_CALL_MATH_SQRT) ? sqrt(x)
                                     : fabs(x);
                            if (ins.dst != 255 && !ov_publish_f64(regs, ins.dst, ip, end, y)) goto error;
                            OVM_NEXT();
                        }
                    }
                }
                if (ic->kind == OVM_CALL_LEN && fn == ic->target_ptr && argc == 1 &&
                    OV_IS_OBJ(regs[ins.b])) {
                    PyObject *x = (PyObject *)(uintptr_t)regs[ins.b].bits;
                    Py_ssize_t sz = -1;
                    if (PyList_CheckExact(x) ||
                        (PyList_Check(x) && Py_TYPE(x)->tp_as_sequence &&
                         Py_TYPE(x)->tp_as_sequence->sq_length == PyList_Type.tp_as_sequence->sq_length))
                        sz = PyList_GET_SIZE(x);
                    else if (PyTuple_CheckExact(x)) sz = PyTuple_GET_SIZE(x);
                    else if (PyDict_CheckExact(x)) sz = PyDict_GET_SIZE(x);
                    else if (PyUnicode_CheckExact(x)) sz = PyUnicode_GET_LENGTH(x);
                    else if (PyBytes_CheckExact(x)) sz = PyBytes_GET_SIZE(x);
                    if (sz >= 0) {
                        if (ins.dst != 255 && !ov_publish_i64(regs, ins.dst, ip, end, (int64_t)sz)) goto error;
                        OVM_NEXT();
                    }
                }
                if (ic->kind == OVM_CALL_BOOL && fn == ic->target_ptr && argc == 1) {
                    int t = ov_is_truthy(&regs[ins.b]);
                    if (EPONA_UNLIKELY(t < 0)) goto error;
                    if (ins.dst != 255) ov_set_bool(&regs[ins.dst], t);
                    OVM_NEXT();
                }
                if (ic->kind == OVM_CALL_INT && fn == ic->target_ptr && argc == 1) {
                    if (OV_IS_OBJ(regs[ins.b])) {
                        PyObject *arg0 = (PyObject *)(uintptr_t)regs[ins.b].bits;
                        if (PyUnicode_CheckExact(arg0)) {
                            PyObject *iv = PyLong_FromUnicodeObject(arg0, 10);
                            if (EPONA_UNLIKELY(!iv)) goto error;
                            if (ins.dst != 255) ov_set_from_steal(&regs[ins.dst], iv);
                            else Py_DECREF(iv);
                            OVM_NEXT();
                        }
                    } else {
                        int64_t iv;
                        if (ov_as_i64(&regs[ins.b], &iv)) {
                            if (ins.dst != 255 && !ov_publish_i64(regs, ins.dst, ip, end, iv)) goto error;
                            OVM_NEXT();
                        }
                    }
                }
                if (ic->kind == OVM_CALL_ISINSTANCE && fn == ic->target_ptr && argc == 2 &&
                    OV_IS_OBJ(regs[ins.b]) && OV_IS_OBJ(regs[ins.b + 1])) {
                    PyObject *x = (PyObject *)(uintptr_t)regs[ins.b].bits;
                    PyObject *cls = (PyObject *)(uintptr_t)regs[ins.b + 1].bits;
                    if (PyType_Check(cls) && Py_TYPE(x) == (PyTypeObject *)cls) {
                        if (ins.dst != 255) ov_set_bool(&regs[ins.dst], 1);
                        OVM_NEXT();
                    }
                }
                if (ic->kind == OVM_CALL_LIST_SUB0 &&
                    fn == ic->target_ptr &&
                    ((PyTypeObject *)fn)->tp_version_tag == ic->version &&
                    ic->version != 0 && argc == 0) {
                    PyTypeObject *cls = (PyTypeObject *)fn;
                    PyObject *inst = cls->tp_alloc(cls, 0);
                    if (EPONA_UNLIKELY(!inst)) goto error;
                    if (ins.dst != 255) ov_set_obj_steal(&regs[ins.dst], inst);
                    else Py_DECREF(inst);
                    OVM_NEXT();
                }
                if (ic->kind == OVM_CALL_PY_FUNC &&
                    fn == ic->target_ptr &&
                    ic->cached_epoch == g_ovm_plan_epoch &&
                    ic->cached_plan != NULL &&
                    PyWeakref_GET_OBJECT(ic->target_wr) == fn &&
                    PyFunction_GET_CODE(fn) == (PyObject *)ic->cached_code &&
                    depth < OVM_MAX_DEPTH &&
                    !epona_tracing_active(ts) &&
                    !epona_monitoring_active(ts, ic->cached_code) &&
                    epona_c_stack_has_headroom(ts)) {
                    ObjVal vargs[8];
                    for (Py_ssize_t k = 0; k < argc; k++) {
                        ObjVal av = regs[ins.b + k];
                        if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                        vargs[k] = av;
                    }
                    ObjVal rv;
                    ObjVal *rv_ptr = (ins.dst != 255) ? &rv : NULL;
                    PyObject *cap = Py_NewRef(ic->cached_cap);
                    int ok = ovm_exec_val(ic->cached_plan, ts, vargs, argc,
                                          ic->cached_globals, ic->cached_builtins,
                                          depth + 1, rv_ptr);
                    if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                    Py_DECREF(cap);
                    if (EPONA_UNLIKELY(!ok)) goto error;
                    if (rv_ptr) ov_move_steal(&regs[ins.dst], &rv);
                    OVM_NEXT();
                }
                if (ic->kind == OVM_CALL_TYPE_INIT &&
                    fn == ic->target_ptr &&
                    ((PyTypeObject *)fn)->tp_version_tag == ic->version &&
                    ic->version != 0 &&
                    ic->cached_epoch == g_ovm_plan_epoch &&
                    ic->cached_plan != NULL &&
                    PyWeakref_GET_OBJECT(ic->init_fn_wr) == ic->init_fn_ptr &&
                    PyFunction_GET_CODE(ic->init_fn_ptr) == (PyObject *)ic->cached_code &&
                    depth < OVM_MAX_DEPTH &&
                    !epona_tracing_active(ts) &&
                    !epona_monitoring_active(ts, ic->cached_code) &&
                    epona_c_stack_has_headroom(ts)) {
                    PyTypeObject *cls = (PyTypeObject *)fn;
                    PyObject *inst = cls->tp_alloc(cls, 0);
                    if (EPONA_UNLIKELY(!inst)) goto error;
                    ObjVal vargs[9];
                    vargs[0] = (ObjVal){(uintptr_t)inst, OV_BORROWED};
                    for (Py_ssize_t k = 0; k < argc; k++) {
                        ObjVal av = regs[ins.b + k];
                        if (av.tag == OV_OBJ) av.tag = OV_BORROWED;
                        vargs[1 + k] = av;
                    }
                    ObjVal irv;
                    PyObject *cap = Py_NewRef(ic->cached_cap);
                    int ok = ovm_exec_val(ic->cached_plan, ts, vargs, argc + 1,
                                          ic->cached_globals, ic->cached_builtins,
                                          depth + 1, &irv);
                    if (ok && g_telemetry_level >= TELEMETRY_COUNTERS) g_total_native_hits++;
                    Py_DECREF(cap);
                    if (EPONA_UNLIKELY(!ok)) { Py_DECREF(inst); goto error; }
                    if (EPONA_UNLIKELY(!OV_IS_OBJ(irv) || (PyObject *)(uintptr_t)irv.bits != Py_None)) {
                        if (irv.tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)irv.bits);
                        Py_DECREF(inst);
                        PyErr_SetString(PyExc_TypeError, "__init__() should return None");
                        goto error;
                    }
                    if (irv.tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)irv.bits);
                    if (ins.dst != 255) ov_set_obj_steal(&regs[ins.dst], inst);
                    else Py_DECREF(inst);
                    OVM_NEXT();
                }
            }
            if (!ovm_call_func_slow(ic, ts, &regs[ins.a], &regs[ins.b], argc, depth,
                                    (ins.dst != 255) ? &regs[ins.dst] : NULL))
                goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_FOR_INIT, OVM_FOR_INIT) {
            if (!ovm_for_init_slow(&iters[ins.dst], &regs[ins.a])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_FOR_NEXT, OVM_FOR_NEXT) {
            OvmIter *it = &iters[ins.a];
            if (it->kind == 1) {
                if (EPONA_LIKELY(it->cur < PyList_GET_SIZE(it->obj))) {
                    ov_set_from_borrowed(&regs[ins.dst], PyList_GET_ITEM(it->obj, it->cur++));
                } else {
                    Py_CLEAR(it->obj);
                    it->kind = 0;
                    ip = ops + ins.aux;
                }
            } else if (it->kind == 3) {
                if (EPONA_LIKELY(it->step > 0 ? (it->cur < it->stop) : (it->cur > it->stop))) {
                    if (!ov_publish_i64(regs, ins.dst, ip, end, it->cur)) goto error;
                    it->cur += it->step;
                } else {
                    it->kind = 0;
                    ip = ops + ins.aux;
                }
            } else if (it->kind == 2) {
                if (EPONA_LIKELY(it->cur < it->stop)) {
                    ov_set_from_borrowed(&regs[ins.dst], PyTuple_GET_ITEM(it->obj, it->cur++));
                } else {
                    Py_CLEAR(it->obj);
                    it->kind = 0;
                    ip = ops + ins.aux;
                }
            } else if (it->kind == 4) {
                PyObject *item = (*Py_TYPE(it->obj)->tp_iternext)(it->obj);
                if (item) {
                    ov_set_from_steal(&regs[ins.dst], item);
                } else if (!PyErr_Occurred() || PyErr_ExceptionMatches(PyExc_StopIteration)) {
                    PyErr_Clear();
                    Py_CLEAR(it->obj);
                    it->kind = 0;
                    ip = ops + ins.aux;
                } else {
                    goto error;
                }
            } else {
                ip = ops + ins.aux;
            }
            OVM_NEXT();
        }
        OVM_CASE(L_BUILD_LIST, OVM_BUILD_LIST) {
            if (!ovm_build_seq_slow(0, &regs[ins.a], ins.aux, &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_BUILD_TUPLE, OVM_BUILD_TUPLE) {
            if (!ovm_build_seq_slow(1, &regs[ins.a], ins.aux, &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_BUILD_MAP, OVM_BUILD_MAP) {
            PyObject *d = PyDict_New();
            if (!d) goto error;
            ov_set_obj_steal(&regs[ins.dst], d);
            OVM_NEXT();
        }
        OVM_CASE(L_BUILD_CONST_KEY_MAP, OVM_BUILD_CONST_KEY_MAP) {
            if (!ovm_build_const_map_slow(&regs[ins.a], &regs[ins.b], ins.aux, &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_MAP_ADD, OVM_MAP_ADD) {
            PyObject *d = OV_IS_OBJ(regs[ins.dst]) ? (PyObject *)(uintptr_t)regs[ins.dst].bits : NULL;
            PyObject *k = ov_to_new_ref(&regs[ins.a]);
            if (!k) goto error;
            PyObject *v = ov_to_new_ref(&regs[ins.b]);
            if (!v) { Py_DECREF(k); goto error; }
            int rc = (d && PyDict_CheckExact(d)) ? PyDict_SetItem(d, k, v) : -1;
            Py_DECREF(k); Py_DECREF(v);
            if (rc < 0) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_LIST_APPEND, OVM_LIST_APPEND) {
            PyObject *lst = OV_IS_OBJ(regs[ins.dst]) ? (PyObject *)(uintptr_t)regs[ins.dst].bits : NULL;
            PyObject *v = ov_to_new_ref(&regs[ins.a]);
            if (!v) goto error;
            int rc = (lst && PyList_CheckExact(lst)) ? PyList_Append(lst, v) : -1;
            Py_DECREF(v);
            if (rc < 0) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_SLICE, OVM_SLICE) {
            if (!ovm_slice_slow(&regs[ins.a], &regs[ins.b], &regs[ins.aux], &regs[ins.dst])) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_UNPACK, OVM_UNPACK) {
            if (!ovm_unpack_slow(&regs[ins.a], &regs[ins.dst], ins.aux)) goto error;
            OVM_NEXT();
        }
        OVM_CASE(L_RETURN, OVM_RETURN) {
            if (out_val) {
                ObjVal rv = regs[ins.a];
                if (rv.tag == OV_OBJ) {
                    regs[ins.a].tag = OV_NONE;
                    *out_val = rv;
                } else if (rv.tag == OV_BORROWED) {
                    PyObject *o = (PyObject *)(uintptr_t)rv.bits;
                    if (o == Py_None) *out_val = rv;
                    else *out_val = (ObjVal){(uintptr_t)Py_NewRef(o), OV_OBJ};
                } else if (EPONA_UNLIKELY(rv.tag == OV_NONE)) {
                    PyErr_SetString(PyExc_UnboundLocalError, "cannot access local variable before assignment");
                    goto error;
                } else {
                    *out_val = rv;
                }
            }
            goto done;
        }
        OVM_CASE(L_RAISE_ASSERT, OVM_RAISE_ASSERT) {
            PyErr_SetNone(PyExc_AssertionError);
            goto error;
        }
        OVM_CASE(L_RAISE, OVM_RAISE) {
            PyObject *exc = ov_to_new_ref(&regs[ins.a]);
            if (!exc) goto error;
            if (PyExceptionClass_Check(exc)) PyErr_SetNone(exc);
            else if (PyExceptionInstance_Check(exc)) PyErr_SetObject((PyObject *)Py_TYPE(exc), exc);
            else PyErr_SetString(PyExc_TypeError, "exceptions must derive from BaseException");
            Py_DECREF(exc);
            goto error;
        }
#if OVM_THREADED
        L_INVALID:
#else
        default:
#endif
            PyErr_SetString(PyExc_RuntimeError, "invalid object VM opcode");
            goto error;
#if !OVM_THREADED
        }
    }
#endif
#undef OVM_NEXT
#undef OVM_CASE
#undef OVM_THREADED

falloff:
    if (out_val) *out_val = (ObjVal){(uintptr_t)Py_None, OV_BORROWED};
done:
    if (EPONA_UNLIKELY(niters > 0)) {
        for (uint8_t i = 0; i < niters; i++) Py_XDECREF(iters[i].obj);
        if (EPONA_LIKELY(used_itls)) tls_ovm_isp -= niters;
        else PyMem_Free(iters);
    }
    for (uint8_t i = 0; i < nregs; i++) {
        if (regs[i].tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)regs[i].bits);
    }
    if (EPONA_LIKELY(used_tls)) tls_ovm_sp -= nregs;
    else PyMem_Free(regs);
    return 1;
error:
    if (EPONA_UNLIKELY(niters > 0)) {
        for (uint8_t i = 0; i < niters; i++) Py_XDECREF(iters[i].obj);
        if (EPONA_LIKELY(used_itls)) tls_ovm_isp -= niters;
        else PyMem_Free(iters);
    }
    for (uint8_t i = 0; i < nregs; i++) {
        if (regs[i].tag == OV_OBJ) Py_DECREF((PyObject *)(uintptr_t)regs[i].bits);
    }
    if (EPONA_LIKELY(used_tls)) tls_ovm_sp -= nregs;
    else PyMem_Free(regs);
    return 0;
}

static PyObject *ovm_exec_top(ObjPlan *plan, PyThreadState *ts, PyObject *const *args,
                              Py_ssize_t nargs, PyObject *globals, PyObject *closure) {
    ObjVal vargs[8];
    for (Py_ssize_t i = 0; i < nargs; i++) {
        PyObject *a = args[i];
        if (a == Py_True) {
            vargs[i] = (ObjVal){1, OV_BOOL};
        } else if (a == Py_False) {
            vargs[i] = (ObjVal){0, OV_BOOL};
        } else {
            vargs[i] = (ObjVal){(uintptr_t)a, OV_BORROWED};
        }
    }
    ObjVal out_val = {0, OV_NONE};
    g_ovm_entries++;
    PyObject *prev_closure = tls_ovm_top_closure;
    tls_ovm_top_closure = closure;
    int ok = ovm_exec_val(plan, ts, vargs, nargs, globals, plan->builtins, 0, &out_val);
    tls_ovm_top_closure = prev_closure;
    if (EPONA_UNLIKELY(!ok)) {
        if (!PyErr_Occurred())
            PyErr_SetString(PyExc_SystemError, "object VM failed without an exception");
        return NULL;
    }
    return ov_into_new_ref(&out_val);
}

static PyObject *run_obj_vm(const void *context, PyObject *const *args, Py_ssize_t nargs,
                            PyObject *globals, int *guard_failed) {
    ObjPlan *plan = (ObjPlan *)context;
    if (EPONA_UNLIKELY(nargs != plan->nargs || plan->has_deref ||
                       plan->generation != g_runtime_generation)) {
        *guard_failed = 1;
        return NULL;
    }
    PyObject *res = ovm_exec_top(plan, PyThreadState_Get(), args, nargs, globals, NULL);
    if (EPONA_UNLIKELY(!res)) {
        *guard_failed = 1;
        return NULL;
    }
    return res;
}

static void free_obj_plan(PyObject *capsule) {
    ObjPlan *p = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!p) { PyErr_Clear(); return; }
    for (uint8_t i = 0; i < p->nattr_ics; i++) {
        for (uint8_t j = 0; j < p->attr_ics[i].count; j++)
            Py_XDECREF(p->attr_ics[i].entries[j].type_wr);
    }
    for (uint8_t i = 0; i < p->nstore_ics; i++) {
        for (uint8_t j = 0; j < p->store_ics[i].count; j++)
            Py_XDECREF(p->store_ics[i].entries[j].type_wr);
    }
    for (uint8_t i = 0; i < p->nmethod_ics; i++) {
        for (uint8_t j = 0; j < p->method_ics[i].count; j++) {
            Py_XDECREF(p->method_ics[i].entries[j].type_wr);
            Py_XDECREF(p->method_ics[i].entries[j].func_wr);
            Py_XDECREF(p->method_ics[i].entries[j].code_wr);
        }
    }
    for (uint8_t i = 0; i < p->ncall_ics; i++) {
        Py_XDECREF(p->call_ics[i].target_wr);
        Py_XDECREF(p->call_ics[i].init_fn_wr);
        Py_XDECREF(p->call_ics[i].code_wr);
    }
    for (uint8_t i = 0; i < p->ninline_guards; i++) {
        for (uint8_t j = 0; j < p->inline_guards[i].count; j++)
            Py_XDECREF(p->inline_guards[i].entries[j].type_wr);
        Py_XDECREF(p->inline_guards[i].func_wr);
        Py_XDECREF(p->inline_guards[i].code_wr);
        Py_XDECREF(p->inline_guards[i].name);
    }
    PyMem_Free(p->attr_ics);
    PyMem_Free(p->store_ics);
    PyMem_Free(p->method_ics);
    PyMem_Free(p->call_ics);
    PyMem_Free(p->inline_guards);
    if (p->globals_epoch) dict_epoch_decref(p->globals_epoch);
    if (p->builtins_epoch) dict_epoch_decref(p->builtins_epoch);
    Py_XDECREF(p->consts);
    Py_XDECREF(p->names);
    Py_XDECREF(p->global_names);
    Py_XDECREF(p->builtins);
    PyMem_Free(p->ops);
    PyMem_Free(p);
}

static PyObject *py_make_object_vm(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *ops_bytes, *consts, *names, *global_names, *globals_dict, *builtins_dict;
    PyObject *inline_guards_tup = NULL;
    int nargs, nregs, niters, nattr_ics, nstore_ics, nmethod_ics, ncall_ics;
    if (!PyArg_ParseTuple(
            args, "O!O!O!O!O!O!iiiiiii|O!",
            &PyBytes_Type, &ops_bytes,
            &PyTuple_Type, &consts,
            &PyTuple_Type, &names,
            &PyTuple_Type, &global_names,
            &PyDict_Type, &globals_dict,
            &PyDict_Type, &builtins_dict,
            &nargs, &nregs, &niters,
            &nattr_ics, &nstore_ics, &nmethod_ics, &ncall_ics,
            &PyTuple_Type, &inline_guards_tup)) {
        return NULL;
    }
    Py_ssize_t blen = PyBytes_GET_SIZE(ops_bytes);
    if (blen <= 0 || (blen % (Py_ssize_t)sizeof(ObjOp)) != 0) Py_RETURN_NONE;
    Py_ssize_t nops = blen / (Py_ssize_t)sizeof(ObjOp);
    Py_ssize_t nconsts = PyTuple_GET_SIZE(consts);
    Py_ssize_t nnames = PyTuple_GET_SIZE(names);
    Py_ssize_t nglobals = PyTuple_GET_SIZE(global_names);
    Py_ssize_t ninline = inline_guards_tup ? PyTuple_GET_SIZE(inline_guards_tup) : 0;

    if (nops > OVM_MAX_OPS || nargs < 0 || nargs > 8 ||
        nregs < nargs || nregs > OVM_MAX_REGS ||
        niters < 0 || niters > OVM_MAX_ITERS ||
        nconsts > OVM_MAX_CONSTS || nnames > OVM_MAX_NAMES || nglobals > OVM_MAX_GLOBALS ||
        nattr_ics < 0 || nattr_ics > OVM_MAX_ATTR_ICS ||
        nstore_ics < 0 || nstore_ics > OVM_MAX_STORE_ICS ||
        nmethod_ics < 0 || nmethod_ics > OVM_MAX_METHOD_ICS ||
        ncall_ics < 0 || ncall_ics > OVM_MAX_CALL_ICS ||
        ninline > OVM_MAX_INLINE_GUARDS) {
        Py_RETURN_NONE;
    }
    for (Py_ssize_t i = 0; i < nnames; i++) {
        if (!PyUnicode_CheckExact(PyTuple_GET_ITEM(names, i))) Py_RETURN_NONE;
    }
    for (Py_ssize_t i = 0; i < nglobals; i++) {
        if (!PyUnicode_CheckExact(PyTuple_GET_ITEM(global_names, i))) Py_RETURN_NONE;
    }

    const ObjOp *raw = (const ObjOp *)PyBytes_AS_STRING(ops_bytes);
    for (Py_ssize_t i = 0; i < nops; i++) {
        ObjOp ins = raw[i];
        switch (ins.op) {
            case OVM_LOAD_CONST:
                if (ins.dst >= nregs || ins.aux >= nconsts) Py_RETURN_NONE;
                break;
            case OVM_LOAD_GLOBAL:
                if (ins.dst >= nregs || ins.aux >= nglobals) Py_RETURN_NONE;
                break;
            case OVM_LOAD_GLOBAL_ATTR:
                if (ins.dst >= nregs || (ins.aux & 0xFF) >= nglobals ||
                    (ins.aux >> 8) >= nnames || ins.extra >= nattr_ics)
                    Py_RETURN_NONE;
                break;
            case OVM_GUARD_METHOD:
                if (ins.dst >= nregs || ins.aux > nops || ins.extra >= ninline)
                    Py_RETURN_NONE;
                break;
            case OVM_STORE_GLOBAL:
                if (ins.a >= nregs || ins.aux >= nglobals) Py_RETURN_NONE;
                break;
            case OVM_MOV:
                if (ins.dst >= nregs || ins.a >= nregs) Py_RETURN_NONE;
                break;
            case OVM_LOAD_ATTR:
                if (ins.dst >= nregs || ins.a >= nregs || ins.aux >= nnames || ins.extra >= nattr_ics)
                    Py_RETURN_NONE;
                break;
            case OVM_STORE_ATTR:
                if (ins.a >= nregs || ins.b >= nregs || ins.aux >= nnames || ins.extra >= nstore_ics)
                    Py_RETURN_NONE;
                break;
            case OVM_SUBSCR_GET:
            case OVM_SUBSCR_SET:
            case OVM_MAP_ADD:
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs) Py_RETURN_NONE;
                break;
            case OVM_BINOP:
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs || ins.aux > OVM_POW)
                    Py_RETURN_NONE;
                break;
            case OVM_UNARY:
                if (ins.dst >= nregs || ins.a >= nregs || ins.aux > OVM_TO_BOOL) Py_RETURN_NONE;
                break;
            case OVM_CMP:
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs || ins.aux > OVM_NOT_IN)
                    Py_RETURN_NONE;
                break;
            case OVM_JMP:
                if (ins.aux > nops) Py_RETURN_NONE;
                break;
            case OVM_JMP_FALSE:
            case OVM_JMP_TRUE:
            case OVM_JMP_NONE:
            case OVM_JMP_NOT_NONE:
                if (ins.a >= nregs || ins.aux > nops) Py_RETURN_NONE;
                break;
            case OVM_CALL_METHOD: {
                int argc = ins.aux & 0xFF;
                int name_idx = ins.aux >> 8;
                if ((ins.dst != 255 && ins.dst >= nregs) || ins.a >= nregs ||
                    argc > 8 || (argc > 0 && ins.b + argc > nregs) ||
                    name_idx >= nnames || ins.extra >= nmethod_ics)
                    Py_RETURN_NONE;
                break;
            }
            case OVM_CALL_FUNC:
                if ((ins.dst != 255 && ins.dst >= nregs) || ins.a >= nregs ||
                    ins.aux > 8 || (ins.aux > 0 && ins.b + ins.aux > nregs) ||
                    ins.extra >= ncall_ics)
                    Py_RETURN_NONE;
                break;
            case OVM_FOR_INIT:
                if (ins.dst >= niters || ins.a >= nregs) Py_RETURN_NONE;
                break;
            case OVM_FOR_NEXT:
                if (ins.a >= niters || ins.dst >= nregs || ins.aux > nops) Py_RETURN_NONE;
                break;
            case OVM_BUILD_LIST:
            case OVM_BUILD_TUPLE:
                if (ins.dst >= nregs || (ins.aux > 0 && ins.a + ins.aux > nregs)) Py_RETURN_NONE;
                break;
            case OVM_BUILD_CONST_KEY_MAP:
                if (ins.dst >= nregs || ins.a >= nregs || ins.aux == 0 || ins.b + ins.aux > nregs)
                    Py_RETURN_NONE;
                break;
            case OVM_BUILD_MAP:
                if (ins.dst >= nregs) Py_RETURN_NONE;
                break;
            case OVM_LIST_APPEND:
                if (ins.dst >= nregs || ins.a >= nregs) Py_RETURN_NONE;
                break;
            case OVM_SLICE:
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs || ins.aux >= nregs)
                    Py_RETURN_NONE;
                break;
            case OVM_UNPACK:
                if (ins.a >= nregs || ins.aux == 0 || ins.dst + ins.aux > nregs) Py_RETURN_NONE;
                break;
            case OVM_RETURN:
            case OVM_RAISE:
                if (ins.a >= nregs) Py_RETURN_NONE;
                break;
            case OVM_RAISE_ASSERT:
                break;
            case OVM_LOAD_DEREF:
                if (ins.dst >= nregs || ins.a >= 16) Py_RETURN_NONE;
                break;
            default:
                Py_RETURN_NONE;
        }
    }

    ObjPlan *p = PyMem_Calloc(1, sizeof(*p));
    if (!p) return PyErr_NoMemory();
    p->ops = PyMem_Malloc((size_t)blen);
    if (!p->ops) { PyMem_Free(p); return PyErr_NoMemory(); }
    memcpy(p->ops, raw, (size_t)blen);

    if (nattr_ics) {
        p->attr_ics = PyMem_Calloc((size_t)nattr_ics, sizeof(OvmAttrIC));
        if (!p->attr_ics) goto oom;
    }
    if (nstore_ics) {
        p->store_ics = PyMem_Calloc((size_t)nstore_ics, sizeof(OvmAttrIC));
        if (!p->store_ics) goto oom;
    }
    if (nmethod_ics) {
        p->method_ics = PyMem_Calloc((size_t)nmethod_ics, sizeof(OvmMethodIC));
        if (!p->method_ics) goto oom;
    }
    if (ncall_ics) {
        p->call_ics = PyMem_Calloc((size_t)ncall_ics, sizeof(OvmCallIC));
        if (!p->call_ics) goto oom;
    }
    if (ninline) {
        p->inline_guards = PyMem_Calloc((size_t)ninline, sizeof(OvmInlineGuard));
        if (!p->inline_guards) goto oom;
        p->ninline_guards = (uint8_t)ninline;
        for (Py_ssize_t i = 0; i < ninline; i++) {
            PyObject *spec = PyTuple_GET_ITEM(inline_guards_tup, i);
            if (!PyTuple_CheckExact(spec) || PyTuple_GET_SIZE(spec) != 3) goto bad_spec;
            PyObject *cls_obj = PyTuple_GET_ITEM(spec, 0);
            PyObject *name_obj = PyTuple_GET_ITEM(spec, 1);
            PyObject *fn_obj = PyTuple_GET_ITEM(spec, 2);
            if (!PyType_Check(cls_obj) || !PyUnicode_CheckExact(name_obj) || !PyFunction_Check(fn_obj))
                goto bad_spec;
            PyTypeObject *tp = (PyTypeObject *)cls_obj;
            PyCodeObject *fn_code = (PyCodeObject *)PyFunction_GET_CODE(fn_obj);
            if (!fn_code || !PyCode_Check(fn_code) ||
                tp->tp_getattro != PyObject_GenericGetAttr || !lookup_safe_mro(tp))
                goto bad_spec;
            if (_PyType_Lookup(tp, name_obj) != fn_obj || !tp->tp_version_tag)
                goto bad_spec;
            OvmInlineGuard *g = &p->inline_guards[i];
            OvmInlineTypeEntry te;
            memset(&te, 0, sizeof(te));
            if (!ovm_fill_dict_guard(tp, name_obj, &te.dict_mode, &te.method_keys,
                                     &te.dk_entries, &te.shadow_index, &te.dict_offset))
                goto bad_spec;
            PyObject *twr = PyWeakref_NewRef(cls_obj, NULL);
            PyObject *fwr = PyWeakref_NewRef(fn_obj, NULL);
            PyObject *cwr = PyWeakref_NewRef((PyObject *)fn_code, NULL);
            if (!twr || !fwr || !cwr) {
                Py_XDECREF(twr); Py_XDECREF(fwr); Py_XDECREF(cwr);
                PyErr_Clear();
                goto bad_spec;
            }
            te.type_wr = twr;
            te.version = tp->tp_version_tag;
            g->entries[0] = te;
            g->count = 1;
            g->func_wr = fwr;
            g->code_wr = cwr;
            g->func_ptr = fn_obj;
            g->code_ptr = fn_code;
            g->name = Py_NewRef(name_obj);
        }
    }

    p->consts = Py_NewRef(consts);
    for (Py_ssize_t i = 0; i < nconsts; i++) {
        PyObject *c = PyTuple_GET_ITEM(consts, i);
        if (c == Py_True) p->const_vals[i] = (ObjVal){1, OV_BOOL};
        else if (c == Py_False) p->const_vals[i] = (ObjVal){0, OV_BOOL};
        else {
            p->const_vals[i] = (ObjVal){(uintptr_t)c, OV_BORROWED};
        }
    }
    p->names = Py_NewRef(names);
    p->global_names = Py_NewRef(global_names);
    p->builtins = Py_NewRef(builtins_dict);
    p->expected_globals = globals_dict;
    p->nops = (uint16_t)nops;
    p->nargs = (uint8_t)nargs;
    p->nregs = (uint8_t)nregs;
    p->niters = (uint8_t)niters;
    p->nglobals = (uint8_t)nglobals;
    p->nattr_ics = (uint8_t)nattr_ics;
    p->nstore_ics = (uint8_t)nstore_ics;
    p->nmethod_ics = (uint8_t)nmethod_ics;
    p->ncall_ics = (uint8_t)ncall_ics;
    p->is_attr_getter = (nops == 2 && nargs == 1 && raw[0].op == OVM_LOAD_ATTR &&
                         raw[0].a == 0 && raw[1].op == OVM_RETURN && raw[1].a == raw[0].dst);
    for (Py_ssize_t i = 0; i < nops; i++) {
        if (raw[i].op == OVM_LOAD_DEREF) { p->has_deref = 1; break; }
    }
    p->generation = g_runtime_generation;

    if (nglobals > 0) {
        ensure_watchers();
        p->globals_epoch = dict_table_get_or_create(globals_dict, 0);
        if (p->globals_epoch) {
            dict_epoch_incref(p->globals_epoch);
            for (Py_ssize_t i = 0; i < nglobals; i++)
                dict_epoch_add_key(p->globals_epoch, PyTuple_GET_ITEM(global_names, i));
        }
        p->builtins_epoch = dict_table_get_or_create(builtins_dict, 1);
        if (p->builtins_epoch) {
            dict_epoch_incref(p->builtins_epoch);
        }
    }

    p->kernel = (ZaCtxKernel){run_obj_vm, p};
    PyObject *cap = PyCapsule_New(p, "epona.ctx_native_fn", free_obj_plan);
    if (!cap) goto oom;
    return cap;

bad_spec:
    if (p->inline_guards) {
        for (uint8_t i = 0; i < p->ninline_guards; i++) {
            for (uint8_t j = 0; j < p->inline_guards[i].count; j++)
                Py_XDECREF(p->inline_guards[i].entries[j].type_wr);
            Py_XDECREF(p->inline_guards[i].func_wr);
            Py_XDECREF(p->inline_guards[i].code_wr);
            Py_XDECREF(p->inline_guards[i].name);
        }
        PyMem_Free(p->inline_guards);
    }
    PyMem_Free(p->attr_ics);
    PyMem_Free(p->store_ics);
    PyMem_Free(p->method_ics);
    PyMem_Free(p->call_ics);
    PyMem_Free(p->ops);
    PyMem_Free(p);
    Py_RETURN_NONE;

oom:
    if (p->globals_epoch) dict_epoch_decref(p->globals_epoch);
    if (p->builtins_epoch) dict_epoch_decref(p->builtins_epoch);
    Py_XDECREF(p->consts);
    Py_XDECREF(p->names);
    Py_XDECREF(p->global_names);
    Py_XDECREF(p->builtins);
    if (p->inline_guards) {
        for (uint8_t i = 0; i < p->ninline_guards; i++) {
            for (uint8_t j = 0; j < p->inline_guards[i].count; j++)
                Py_XDECREF(p->inline_guards[i].entries[j].type_wr);
            Py_XDECREF(p->inline_guards[i].func_wr);
            Py_XDECREF(p->inline_guards[i].code_wr);
            Py_XDECREF(p->inline_guards[i].name);
        }
        PyMem_Free(p->inline_guards);
    }
    PyMem_Free(p->attr_ics);
    PyMem_Free(p->store_ics);
    PyMem_Free(p->method_ics);
    PyMem_Free(p->call_ics);
    PyMem_Free(p->ops);
    PyMem_Free(p);
    return PyErr_NoMemory();
}

static PyObject *py_ovm_stats(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    return Py_BuildValue(
        "{s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "ovm_entries", (unsigned long long)g_ovm_entries,
        "ovm_calls_out", (unsigned long long)g_ovm_exits,
        "ovm_backoffs", (unsigned long long)g_ovm_backoffs,
        "ovm_skipped", (unsigned long long)g_ovm_skipped,
        "ovm_ns", (unsigned long long)g_ovm_ns,
        "attr_misses", (unsigned long long)g_ovm_attr_misses,
        "store_misses", (unsigned long long)g_ovm_store_misses,
        "method_misses", (unsigned long long)g_ovm_method_misses,
        "call_slow", (unsigned long long)g_ovm_call_slow,
        "binop_slow", (unsigned long long)g_ovm_binop_slow,
        "cmp_slow", (unsigned long long)g_ovm_cmp_slow);
}

#endif /* EPONA_PY_312 */
#endif /* EPONA_OBJECT_VM_H */
