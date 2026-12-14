#ifndef EPONA_PY_FRAME_ADAPTER_H
#define EPONA_PY_FRAME_ADAPTER_H

/* Narrow version-specific CPython frame, monitoring, code-extra, and opcode adapter.
 * Supports ordinary GIL-enabled CPython 3.11, 3.12, 3.13, 3.14, and 3.15.
 * Free-threaded (Py_GIL_DISABLED) builds are explicitly rejected until ownership,
 * synchronization, and interpreter-local state are qualified separately.
 */

#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE_MODULE
#include <Python.h>

#ifdef Py_GIL_DISABLED
#  error "_epona_hook does not support free-threaded CPython builds yet"
#endif

#if PY_VERSION_HEX < 0x030B0000 || PY_VERSION_HEX >= 0x03100000
#  error "_epona_hook supports GIL-enabled CPython 3.11 through 3.15 only"
#endif

#include <opcode.h>
#ifdef EPONA_DEFINE_OPCODE_TABLES
#  if PY_VERSION_HEX >= 0x030D0000
#    define NEED_OPCODE_METADATA
#    include <internal/pycore_opcode_metadata.h>
#  else
#    define NEED_OPCODE_TABLES
#    include <internal/pycore_opcode.h>
#  endif
#endif
#if PY_VERSION_HEX >= 0x030E0000
#  include <internal/pycore_interpframe.h>
#  include <internal/pycore_instruments.h>
#  include <internal/pycore_stackref.h>
#  include <internal/pycore_tstate.h>
#else
#  include <internal/pycore_frame.h>
#endif
#include <internal/pycore_interp.h>
#if PY_VERSION_HEX >= 0x030C0000 && PY_VERSION_HEX < 0x030D0000
#  include <internal/pycore_dict.h>
#  include <internal/pycore_object.h>
#  include <structmember.h>
#endif
#undef Py_BUILD_CORE
#undef Py_BUILD_CORE_MODULE

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "platform_compat.h"

#define EPONA_PY_311 (PY_VERSION_HEX >= 0x030B0000 && PY_VERSION_HEX < 0x030C0000)
#define EPONA_PY_312 (PY_VERSION_HEX >= 0x030C0000 && PY_VERSION_HEX < 0x030D0000)
#define EPONA_PY_313 (PY_VERSION_HEX >= 0x030D0000 && PY_VERSION_HEX < 0x030E0000)
#define EPONA_PY_314_PLUS (PY_VERSION_HEX >= 0x030E0000)

/* PyDict_Watch / PyType_Watch / PyFunction_AddWatcher / PyFunction_SetVectorcall were introduced in CPython 3.12. */
#define EPONA_HAS_WATCHERS (PY_VERSION_HEX >= 0x030C0000)
#define EPONA_HAS_FUNC_WATCHERS (PY_VERSION_HEX >= 0x030C0000)

/* =========================================================================
 * Code-extra API (3.11 private -> 3.12+ PyUnstable)
 * ========================================================================= */

static inline Py_ssize_t epona_request_code_extra_index(freefunc free_cb) {
#if EPONA_PY_311
    return _PyEval_RequestCodeExtraIndex(free_cb);
#else
    return PyUnstable_Eval_RequestCodeExtraIndex(free_cb);
#endif
}

static inline int epona_code_get_extra(PyObject *code, Py_ssize_t index, void **extra) {
#if EPONA_PY_311
    return _PyCode_GetExtra(code, index, extra);
#else
    return PyUnstable_Code_GetExtra(code, index, extra);
#endif
}

static inline int epona_code_set_extra(PyObject *code, Py_ssize_t index, void *extra) {
#if EPONA_PY_311
    return _PyCode_SetExtra(code, index, extra);
#else
    return PyUnstable_Code_SetExtra(code, index, extra);
#endif
}

/* =========================================================================
 * Interpreter frame accessors (code, funcobj, stacktop, arguments)
 * ========================================================================= */

static inline PyCodeObject *epona_frame_get_code(const _PyInterpreterFrame *frame) {
#if EPONA_PY_311 || EPONA_PY_312
    return frame->f_code;
#elif EPONA_PY_313
    PyObject *ex = frame->f_executable;
    if (EPONA_UNLIKELY(ex == NULL || !PyCode_Check(ex))) return NULL;
    return (PyCodeObject *)ex;
#else /* 3.14+ */
    if (EPONA_UNLIKELY(PyStackRef_IsNull(frame->f_executable))) return NULL;
    PyObject *ex = PyStackRef_AsPyObjectBorrow(frame->f_executable);
    if (EPONA_UNLIKELY(ex == NULL || !PyCode_Check(ex))) return NULL;
    return (PyCodeObject *)ex;
#endif
}

static inline PyObject *epona_frame_get_funcobj(const _PyInterpreterFrame *frame) {
#if EPONA_PY_311
    return (PyObject *)frame->f_func;
#elif EPONA_PY_312 || EPONA_PY_313
    return frame->f_funcobj;
#else /* 3.14+ */
    if (PyStackRef_IsNull(frame->f_funcobj)) return NULL;
    return PyStackRef_AsPyObjectBorrow(frame->f_funcobj);
#endif
}

static inline int epona_frame_stacktop(const _PyInterpreterFrame *frame) {
#if EPONA_PY_314_PLUS
    if (EPONA_UNLIKELY(frame->stackpointer == NULL)) return 0;
    return (int)(frame->stackpointer - frame->localsplus);
#else
    return frame->stacktop;
#endif
}

static inline PyObject *epona_frame_get_local_borrowed(const _PyInterpreterFrame *frame, int idx) {
#if EPONA_PY_314_PLUS
    _PyStackRef r = frame->localsplus[idx];
    if (EPONA_UNLIKELY(PyStackRef_IsNullOrInt(r))) return NULL;
    return PyStackRef_AsPyObjectBorrow(r);
#else
    return frame->localsplus[idx];
#endif
}

/* Extract up to 8 positional argument pointers from frame->localsplus.
 * On 3.11-3.13, returns frame->localsplus directly with zero copying.
 * On 3.14+, unwraps _PyStackRef values into caller-provided buf[8]; returns 0
 * if any slot is null or a tagged int (forcing clean CPython fallback). */
static inline int epona_frame_extract_args(
    const _PyInterpreterFrame *frame,
    int nargs,
    PyObject *buf[8],
    PyObject *const **out_args
) {
#if EPONA_PY_314_PLUS
    for (int i = 0; i < nargs; i++) {
        _PyStackRef r = frame->localsplus[i];
        if (EPONA_UNLIKELY(PyStackRef_IsNullOrInt(r))) {
            return 0;
        }
        buf[i] = PyStackRef_AsPyObjectBorrow(r);
    }
    *out_args = buf;
    return 1;
#else
    (void)nargs;
    (void)buf;
    *out_args = frame->localsplus;
    return 1;
#endif
}

/* Fast exact int64 extraction using CPython 3.12+ inline compact-int representation
 * before falling back to PyLong_AsLongLongAndOverflow. Rejects bool and int subclasses. */
static inline int epona_extract_i64_fast(PyObject *obj, int64_t *out) {
    if (EPONA_UNLIKELY(Py_TYPE(obj) != &PyLong_Type)) {
        return 0;
    }
#if PY_VERSION_HEX >= 0x030C0000
    const PyLongObject *lo = (const PyLongObject *)obj;
    if (EPONA_LIKELY(PyUnstable_Long_IsCompact(lo))) {
        *out = (int64_t)PyUnstable_Long_CompactValue(lo);
        return 1;
    }
#endif
    int ov = 0;
    long long v = PyLong_AsLongLongAndOverflow(obj, &ov);
    if (EPONA_UNLIKELY(ov != 0 || (v == -1 && PyErr_Occurred()))) {
        if (PyErr_Occurred()) PyErr_Clear();
        return 0;
    }
    *out = (int64_t)v;
    return 1;
}

/* =========================================================================
 * Monitoring, tracing, and profiling detection
 * ========================================================================= */

static inline int epona_bytes_nonzero(const uint8_t *buf, size_t len) {
    if (len >= 8 && len <= 16) {
        uint64_t lo, hi;
        memcpy(&lo, buf, 8);
        memcpy(&hi, buf + len - 8, 8);
        return (lo | hi) != 0;
    }
    for (size_t i = 0; i < len; i++) {
        if (buf[i] != 0) return 1;
    }
    return 0;
}

static inline int epona_tracing_active(PyThreadState *tstate) {
    if (EPONA_UNLIKELY(tstate->c_tracefunc != NULL || tstate->c_profilefunc != NULL)) {
        return 1;
    }
#if EPONA_PY_311
    if (EPONA_UNLIKELY(tstate->cframe != NULL && tstate->cframe->use_tracing != 0)) {
        return 1;
    }
#endif
    return 0;
}

static inline int epona_monitoring_active(PyThreadState *tstate, PyCodeObject *code) {
#if EPONA_PY_311
    (void)tstate;
    (void)code;
    return 0;
#else
    if (EPONA_UNLIKELY(epona_bytes_nonzero(
            tstate->interp->monitors.tools,
            sizeof(tstate->interp->monitors.tools)))) {
        return 1;
    }
    if (EPONA_UNLIKELY(code->_co_monitoring != NULL)) {
        if (epona_bytes_nonzero(
                code->_co_monitoring->local_monitors.tools,
                sizeof(code->_co_monitoring->local_monitors.tools))) {
            return 1;
        }
    }
    return 0;
#endif
}

/* Guard native dispatch against overflowing smaller OS thread stacks (e.g. 1 MB on
 * Windows) when Python recursion is already deep and a native recursive kernel would
 * push hundreds of additional native frames below CPython's C stack soft limit. */
static inline int epona_c_stack_has_headroom(PyThreadState *tstate) {
#if EPONA_PY_311
    if (EPONA_UNLIKELY(tstate->recursion_remaining < 200)) {
        return 0;
    }
#else
    if (EPONA_UNLIKELY(tstate->py_recursion_remaining < 200)) {
        return 0;
    }
#endif
#if EPONA_PY_312 || EPONA_PY_313
    if (EPONA_UNLIKELY(tstate->c_recursion_remaining < 100)) {
        return 0;
    }
#endif
#if EPONA_PY_314_PLUS
    _PyThreadStateImpl *_ts = (_PyThreadStateImpl *)tstate;
    uintptr_t soft = _ts->c_stack_soft_limit;
    if (soft != 0) {
        volatile uintptr_t sp_probe = 0;
        uintptr_t here = (uintptr_t)&sp_probe;
        const uintptr_t headroom = (uintptr_t)(256 * 1024);
        if (_ts->c_stack_top > soft) {
            if (EPONA_UNLIKELY(here <= soft || (here - soft) < headroom)) {
                return 0;
            }
        } else if (_ts->c_stack_top != 0 && _ts->c_stack_top < soft) {
            if (EPONA_UNLIKELY(here >= soft || (soft - here) < headroom)) {
                return 0;
            }
        }
    }
#endif
    return 1;
}

/* =========================================================================
 * Frame ownership validation and reentrant-destructor-safe frame teardown
 * ========================================================================= */

static inline int epona_can_pop_frame_fast(PyThreadState *tstate, _PyInterpreterFrame *frame) {
    if (EPONA_UNLIKELY(
            frame->owner != FRAME_OWNED_BY_THREAD ||
            frame->frame_obj != NULL ||
            tstate->datastack_chunk == NULL ||
            !((PyObject **)frame > &tstate->datastack_chunk->data[0]) ||
            !((PyObject **)frame < tstate->datastack_top))) {
        return 0;
    }
#if PY_VERSION_HEX < 0x030D0000
    if (EPONA_UNLIKELY(tstate->cframe != NULL && tstate->cframe->current_frame == frame)) {
        return 0;
    }
#else
    if (EPONA_UNLIKELY(tstate->current_frame == frame)) {
        return 0;
    }
#endif
    return 1;
}

#if EPONA_PY_314_PLUS

static EPONA_COLD void epona_clear_and_pop_frame_slow(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    int top = epona_frame_stacktop(frame);
    int need = (top > 0 ? top : 0) + 4;
    _PyStackRef *srefs = (_PyStackRef *)malloc((size_t)need * sizeof(_PyStackRef));
    if (!srefs) {
        for (int i = 0; i < top; i++) {
            _PyStackRef r = frame->localsplus[i];
            frame->localsplus[i] = PyStackRef_NULL;
            PyStackRef_XCLOSE(r);
        }
        frame->stackpointer = frame->localsplus;
        _PyStackRef fn = frame->f_funcobj;
        _PyStackRef ex = frame->f_executable;
        frame->f_funcobj = PyStackRef_NULL;
        frame->f_executable = PyStackRef_NULL;
        PyObject *flocals = frame->f_locals;
        PyFrameObject *fobj = frame->frame_obj;
        frame->f_locals = NULL;
        frame->frame_obj = NULL;
        tstate->datastack_top = (PyObject **)frame;
        PyStackRef_XCLOSE(fn);
        PyStackRef_XCLOSE(ex);
        Py_XDECREF(flocals);
        Py_XDECREF(fobj);
        return;
    }
    int count = 0;
    for (int i = 0; i < top; i++) {
        _PyStackRef r = frame->localsplus[i];
        if (!PyStackRef_IsNull(r)) {
            srefs[count++] = r;
            frame->localsplus[i] = PyStackRef_NULL;
        }
    }
    frame->stackpointer = frame->localsplus;
    if (!PyStackRef_IsNull(frame->f_funcobj)) {
        srefs[count++] = frame->f_funcobj;
        frame->f_funcobj = PyStackRef_NULL;
    }
    if (!PyStackRef_IsNull(frame->f_executable)) {
        srefs[count++] = frame->f_executable;
        frame->f_executable = PyStackRef_NULL;
    }
    PyObject *flocals = frame->f_locals;
    PyFrameObject *fobj = frame->frame_obj;
    frame->f_locals = NULL;
    frame->frame_obj = NULL;

    /* Pop interpreter datastack BEFORE any destructor can push new frames! */
    tstate->datastack_top = (PyObject **)frame;

    for (int i = 0; i < count; i++) {
        PyStackRef_CLOSE(srefs[i]);
    }
    Py_XDECREF(flocals);
    Py_XDECREF(fobj);
    free(srefs);
}

static EPONA_NOINLINE void epona_clear_and_pop_frame(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    int top = epona_frame_stacktop(frame);
    if (EPONA_UNLIKELY(top > 12 || frame->f_locals != NULL || frame->frame_obj != NULL)) {
        epona_clear_and_pop_frame_slow(tstate, frame);
        return;
    }
    _PyStackRef srefs[12];
    int count = 0;
    for (int i = 0; i < top; i++) {
        _PyStackRef r = frame->localsplus[i];
        if (!PyStackRef_IsNull(r)) {
            srefs[count++] = r;
            frame->localsplus[i] = PyStackRef_NULL;
        }
    }
    frame->stackpointer = frame->localsplus;
    _PyStackRef funcobj = frame->f_funcobj;
    _PyStackRef execobj = frame->f_executable;
    frame->f_funcobj = PyStackRef_NULL;
    frame->f_executable = PyStackRef_NULL;

    tstate->datastack_top = (PyObject **)frame;

    for (int i = 0; i < count; i++) {
        PyStackRef_CLOSE(srefs[i]);
    }
    PyStackRef_XCLOSE(funcobj);
    PyStackRef_XCLOSE(execobj);
}

#elif EPONA_PY_311

/* In CPython 3.11, the caller (_PyEval_Vector / frame exit) clears and pops the
 * interpreter frame after _PyEval_EvalFrame returns. Starting in CPython 3.12,
 * _PyEval_EvalFrame itself owns clearing and popping the frame. */
static inline void epona_clear_and_pop_frame(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    (void)tstate;
    (void)frame;
}

#else /* CPython 3.12, 3.13 */

static EPONA_COLD void epona_clear_and_pop_frame_slow(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    int top = frame->stacktop;
    int need = (top > 0 ? top : 0) + 4;
    PyObject **refs = (PyObject **)malloc((size_t)need * sizeof(PyObject *));
    if (!refs) {
        for (int i = 0; i < top; i++) Py_CLEAR(frame->localsplus[i]);
        frame->stacktop = 0;
#if EPONA_PY_311
        Py_CLEAR(frame->f_func);
#else
        Py_CLEAR(frame->f_funcobj);
#endif
        Py_CLEAR(frame->f_locals);
        Py_CLEAR(frame->frame_obj);
#if EPONA_PY_313
        Py_CLEAR(frame->f_executable);
#else
        Py_CLEAR(frame->f_code);
#endif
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
#if EPONA_PY_311
    if (frame->f_func) { refs[count++] = (PyObject *)frame->f_func; frame->f_func = NULL; }
#else
    if (frame->f_funcobj) { refs[count++] = frame->f_funcobj; frame->f_funcobj = NULL; }
#endif
    if (frame->f_locals)  { refs[count++] = frame->f_locals;  frame->f_locals = NULL; }
    if (frame->frame_obj) { refs[count++] = (PyObject *)frame->frame_obj; frame->frame_obj = NULL; }
#if EPONA_PY_313
    PyObject *fcode = frame->f_executable;
    frame->f_executable = NULL;
#else
    PyObject *fcode = (PyObject *)frame->f_code;
    frame->f_code = NULL;
#endif
    if (fcode) refs[count++] = fcode;

    tstate->datastack_top = (PyObject **)frame;
    for (int i = 0; i < count; i++) {
        Py_DECREF(refs[i]);
    }
    free(refs);
}

static EPONA_NOINLINE void epona_clear_and_pop_frame(
    PyThreadState *tstate,
    _PyInterpreterFrame *frame
) {
    int top = frame->stacktop;
    if (EPONA_UNLIKELY(top > 12 || frame->f_locals != NULL || frame->frame_obj != NULL)) {
        epona_clear_and_pop_frame_slow(tstate, frame);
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
#if EPONA_PY_311
    PyObject *funcobj = (PyObject *)frame->f_func;
    frame->f_func = NULL;
#else
    PyObject *funcobj = frame->f_funcobj;
    frame->f_funcobj = NULL;
#endif
#if EPONA_PY_313
    PyObject *fcode = frame->f_executable;
    frame->f_executable = NULL;
#else
    PyObject *fcode = (PyObject *)frame->f_code;
    frame->f_code = NULL;
#endif

    /* Pop interpreter datastack BEFORE any destructor can push new frames! */
    tstate->datastack_top = (PyObject **)frame;

    for (int i = 0; i < count; i++) {
        Py_DECREF(refs[i]);
    }
    Py_XDECREF(funcobj);
    Py_XDECREF(fcode);
}

#endif /* EPONA_PY_314_PLUS */

/* =========================================================================
 * Version-correct in-place loop opcode scan (zero allocations)
 * ========================================================================= */

/* A cold admission hint only. The Python matcher verifies the entire
 * deoptimized code stream and exception table before attaching. */
static inline int epona_two_iterators(PyCodeObject *code) {
    if (Py_SIZE(code) > 256 || PyTuple_GET_SIZE(code->co_names) > 4) return 0;
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    int loops = 0;
    for (Py_ssize_t i = 0; i < Py_SIZE(code);) {
#if EPONA_PY_311
        uint8_t op = _PyOpcode_Deopt[_Py_OPCODE(units[i])];
#else
        uint8_t op = _PyOpcode_Deopt[units[i].op.code];
#endif
        if (op == FOR_ITER) loops++;
        i += 1 + _PyOpcode_Caches[op];
    }
    return loops == 2;
}

static inline int epona_code_likely_has_loop(PyCodeObject *code) {
    Py_ssize_t n = Py_SIZE(code);
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    for (Py_ssize_t i = 0; i < n; i++) {
#if EPONA_PY_311
        uint8_t op = (uint8_t)_Py_OPCODE(units[i]);
#else
        uint8_t op = units[i].op.code;
#endif
        switch (op) {
#ifdef JUMP_BACKWARD
            case JUMP_BACKWARD:
#endif
#ifdef JUMP_BACKWARD_NO_INTERRUPT
            case JUMP_BACKWARD_NO_INTERRUPT:
#endif
#ifdef JUMP_BACKWARD_QUICK
            case JUMP_BACKWARD_QUICK:
#endif
#ifdef JUMP_BACKWARD_JIT
            case JUMP_BACKWARD_JIT:
#endif
#ifdef JUMP_BACKWARD_NO_JIT
            case JUMP_BACKWARD_NO_JIT:
#endif
#ifdef FOR_ITER
            case FOR_ITER:
#endif
#ifdef FOR_ITER_LIST
            case FOR_ITER_LIST:
#endif
#ifdef FOR_ITER_TUPLE
            case FOR_ITER_TUPLE:
#endif
#ifdef FOR_ITER_RANGE
            case FOR_ITER_RANGE:
#endif
#ifdef FOR_ITER_GEN
            case FOR_ITER_GEN:
#endif
#ifdef INSTRUMENTED_JUMP_BACKWARD
            case INSTRUMENTED_JUMP_BACKWARD:
#endif
#ifdef INSTRUMENTED_FOR_ITER
            case INSTRUMENTED_FOR_ITER:
#endif
                return 1;
            default:
                break;
        }
    }
    return 0;
}

#ifdef EPONA_DEFINE_OPCODE_TABLES
/* Populate version-specific supported canonical opcode bitmap matching
 * src/epona/tier3/bytecode_frontend.py:_SUPPORTED_OPNAMES. */
static void epona_init_supported_opcodes(uint8_t table[256]) {
    memset(table, 0, 256);
#define EPONA_ALLOW_OP(name) table[(uint8_t)(name)] = 1
#ifdef RESUME
    EPONA_ALLOW_OP(RESUME);
#endif
#ifdef NOP
    EPONA_ALLOW_OP(NOP);
#endif
#ifdef CACHE
    EPONA_ALLOW_OP(CACHE);
#endif
#ifdef PRECALL
    EPONA_ALLOW_OP(PRECALL);
#endif
#ifdef COPY_FREE_VARS
    EPONA_ALLOW_OP(COPY_FREE_VARS);
#endif
#ifdef EXTENDED_ARG
    EPONA_ALLOW_OP(EXTENDED_ARG);
#endif
#ifdef NOT_TAKEN
    EPONA_ALLOW_OP(NOT_TAKEN);
#endif
#ifdef LOAD_DEREF
    EPONA_ALLOW_OP(LOAD_DEREF);
#endif
#ifdef END_FOR
    EPONA_ALLOW_OP(END_FOR);
#endif
#ifdef POP_ITER
    EPONA_ALLOW_OP(POP_ITER);
#endif
#ifdef PUSH_NULL
    EPONA_ALLOW_OP(PUSH_NULL);
#endif
#ifdef POP_TOP
    EPONA_ALLOW_OP(POP_TOP);
#endif
#ifdef COPY
    EPONA_ALLOW_OP(COPY);
#endif
#ifdef SWAP
    EPONA_ALLOW_OP(SWAP);
#endif
#ifdef LOAD_CONST
    EPONA_ALLOW_OP(LOAD_CONST);
#endif
#ifdef LOAD_SMALL_INT
    EPONA_ALLOW_OP(LOAD_SMALL_INT);
#endif
#ifdef LOAD_COMMON_CONSTANT
    EPONA_ALLOW_OP(LOAD_COMMON_CONSTANT);
#endif
#ifdef LOAD_FAST
    EPONA_ALLOW_OP(LOAD_FAST);
#endif
#ifdef LOAD_FAST_CHECK
    EPONA_ALLOW_OP(LOAD_FAST_CHECK);
#endif
#ifdef LOAD_FAST_BORROW
    EPONA_ALLOW_OP(LOAD_FAST_BORROW);
#endif
#ifdef LOAD_FAST_AND_CLEAR
    EPONA_ALLOW_OP(LOAD_FAST_AND_CLEAR);
#endif
#ifdef LOAD_FAST_LOAD_FAST
    EPONA_ALLOW_OP(LOAD_FAST_LOAD_FAST);
#endif
#ifdef LOAD_FAST_BORROW_LOAD_FAST_BORROW
    EPONA_ALLOW_OP(LOAD_FAST_BORROW_LOAD_FAST_BORROW);
#endif
#ifdef STORE_FAST
    EPONA_ALLOW_OP(STORE_FAST);
#endif
#ifdef STORE_FAST_LOAD_FAST
    EPONA_ALLOW_OP(STORE_FAST_LOAD_FAST);
#endif
#ifdef STORE_FAST_STORE_FAST
    EPONA_ALLOW_OP(STORE_FAST_STORE_FAST);
#endif
#ifdef LOAD_GLOBAL
    EPONA_ALLOW_OP(LOAD_GLOBAL);
#endif
#ifdef LOAD_ATTR
    EPONA_ALLOW_OP(LOAD_ATTR);
#endif
#ifdef LOAD_METHOD
    EPONA_ALLOW_OP(LOAD_METHOD);
#endif
#ifdef BUILD_LIST
    EPONA_ALLOW_OP(BUILD_LIST);
#endif
#ifdef LIST_APPEND
    EPONA_ALLOW_OP(LIST_APPEND);
#endif
#ifdef BUILD_CONST_KEY_MAP
    EPONA_ALLOW_OP(BUILD_CONST_KEY_MAP);
#endif
#ifdef BUILD_TUPLE
    EPONA_ALLOW_OP(BUILD_TUPLE);
#endif
#ifdef UNPACK_SEQUENCE
    EPONA_ALLOW_OP(UNPACK_SEQUENCE);
#endif
#ifdef BINARY_OP
    EPONA_ALLOW_OP(BINARY_OP);
#endif
#ifdef UNARY_NEGATIVE
    EPONA_ALLOW_OP(UNARY_NEGATIVE);
#endif
#ifdef UNARY_POSITIVE
    EPONA_ALLOW_OP(UNARY_POSITIVE);
#endif
#ifdef UNARY_INVERT
    EPONA_ALLOW_OP(UNARY_INVERT);
#endif
#ifdef UNARY_NOT
    EPONA_ALLOW_OP(UNARY_NOT);
#endif
#ifdef TO_BOOL
    EPONA_ALLOW_OP(TO_BOOL);
#endif
#ifdef COMPARE_OP
    EPONA_ALLOW_OP(COMPARE_OP);
#endif
#ifdef BINARY_SUBSCR
    EPONA_ALLOW_OP(BINARY_SUBSCR);
#endif
#ifdef STORE_SUBSCR
    EPONA_ALLOW_OP(STORE_SUBSCR);
#endif
#ifdef BINARY_SLICE
    EPONA_ALLOW_OP(BINARY_SLICE);
#endif
#ifdef STORE_SLICE
    EPONA_ALLOW_OP(STORE_SLICE);
#endif
#ifdef BUILD_SLICE
    EPONA_ALLOW_OP(BUILD_SLICE);
#endif
#ifdef CALL
    EPONA_ALLOW_OP(CALL);
#endif
#ifdef GET_ITER
    EPONA_ALLOW_OP(GET_ITER);
#endif
#ifdef FOR_ITER
    EPONA_ALLOW_OP(FOR_ITER);
#endif
#ifdef JUMP_FORWARD
    EPONA_ALLOW_OP(JUMP_FORWARD);
#endif
#ifdef JUMP_BACKWARD
    EPONA_ALLOW_OP(JUMP_BACKWARD);
#endif
#ifdef JUMP_BACKWARD_NO_INTERRUPT
    EPONA_ALLOW_OP(JUMP_BACKWARD_NO_INTERRUPT);
#endif
#ifdef POP_JUMP_IF_FALSE
    EPONA_ALLOW_OP(POP_JUMP_IF_FALSE);
#endif
#ifdef POP_JUMP_IF_TRUE
    EPONA_ALLOW_OP(POP_JUMP_IF_TRUE);
#endif
#ifdef POP_JUMP_FORWARD_IF_FALSE
    EPONA_ALLOW_OP(POP_JUMP_FORWARD_IF_FALSE);
#endif
#ifdef POP_JUMP_FORWARD_IF_TRUE
    EPONA_ALLOW_OP(POP_JUMP_FORWARD_IF_TRUE);
#endif
#ifdef POP_JUMP_BACKWARD_IF_FALSE
    EPONA_ALLOW_OP(POP_JUMP_BACKWARD_IF_FALSE);
#endif
#ifdef POP_JUMP_BACKWARD_IF_TRUE
    EPONA_ALLOW_OP(POP_JUMP_BACKWARD_IF_TRUE);
#endif
#ifdef RETURN_VALUE
    EPONA_ALLOW_OP(RETURN_VALUE);
#endif
#ifdef RETURN_CONST
    EPONA_ALLOW_OP(RETURN_CONST);
#endif
#undef EPONA_ALLOW_OP
}

/* Check whether an attribute name loaded by LOAD_ATTR/LOAD_METHOD is supported
 * by Tier 3 lifter (math.* functions/constants and fresh list .append). */
static inline int epona_is_supported_attr_name(PyObject *name_obj) {
    if (name_obj == NULL || !PyUnicode_CheckExact(name_obj) || !PyUnicode_IS_ASCII(name_obj)) {
        return 0;
    }
    Py_ssize_t len = PyUnicode_GET_LENGTH(name_obj);
    const char *s = (const char *)PyUnicode_1BYTE_DATA(name_obj);
    switch (len) {
        case 1:
            return s[0] == 'e';
        case 2:
            return memcmp(s, "pi", 2) == 0;
        case 3:
            return memcmp(s, "sin", 3) == 0 || memcmp(s, "cos", 3) == 0 ||
                   memcmp(s, "tan", 3) == 0 || memcmp(s, "exp", 3) == 0 ||
                   memcmp(s, "log", 3) == 0 || memcmp(s, "tau", 3) == 0 ||
                   memcmp(s, "pop", 3) == 0;
        case 4:
            return memcmp(s, "sqrt", 4) == 0 || memcmp(s, "asin", 4) == 0 ||
                   memcmp(s, "acos", 4) == 0 || memcmp(s, "atan", 4) == 0 ||
                   memcmp(s, "log2", 4) == 0 || memcmp(s, "fabs", 4) == 0 ||
                   memcmp(s, "ceil", 4) == 0;
        case 5:
            return memcmp(s, "atan2", 5) == 0 || memcmp(s, "log10", 5) == 0 ||
                   memcmp(s, "floor", 5) == 0 || memcmp(s, "hypot", 5) == 0;
        case 6:
            return memcmp(s, "append", 6) == 0 || memcmp(s, "insert", 6) == 0;
        case 11:
            return memcmp(s, "iter_unpack", 11) == 0;
        case 7:
            return memcmp(s, "radians", 7) == 0 || memcmp(s, "degrees", 7) == 0;
        default:
            return 0;
    }
}

typedef struct {
    const char *reason;
    int opcode;
    PyObject *name; /* borrowed from the code object's names tuple */
} EponaScreenDetail;

static inline int epona_screen_reject(EponaScreenDetail *detail, const char *reason,
                                      int opcode, PyObject *name) {
    if (detail) *detail = (EponaScreenDetail){reason, opcode, name};
    return 0;
}

/* Zero-allocation single-pass static bytecode & attribute screen.
 * Returns 1 if code may be eligible for Tier 3 specialization, 0 if permanently ineligible.
 * Sets *out_has_loop to 1 if a loop opcode is present. */
static inline int epona_code_static_screen_detail(
    PyCodeObject *code,
    const uint8_t supported_opcodes[256],
    int *out_has_loop,
    EponaScreenDetail *detail
) {
    *out_has_loop = 0;
    if (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE |
                          CO_VARARGS | CO_VARKEYWORDS)) {
        return epona_screen_reject(detail, "function_flags", -1, NULL);
    }
    if (code->co_argcount > 8 || code->co_kwonlyargcount != 0) {
        return epona_screen_reject(detail, "signature", -1, NULL);
    }
    if (code->co_ncellvars != 0) {
        return epona_screen_reject(detail, "closure_cells", -1, NULL);
    }
    if (code->co_name && PyUnicode_Check(code->co_name)) {
        Py_ssize_t nlen = 0;
        const char *nm = PyUnicode_AsUTF8AndSize(code->co_name, &nlen);
        if (nm && nlen > 0 && nm[0] == '<') {
            return epona_screen_reject(detail, "internal_code_name", -1, NULL);
        }
    }

    int has_exctab = (code->co_exceptiontable != NULL &&
                      PyBytes_Check(code->co_exceptiontable) &&
                      PyBytes_GET_SIZE(code->co_exceptiontable) > 0);
    PyObject *names = code->co_names;
    Py_ssize_t nnames = (names && PyTuple_Check(names)) ? PyTuple_GET_SIZE(names) : 0;

    Py_ssize_t n = Py_SIZE(code);
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    uint32_t ext_arg = 0;
    int has_loop = 0;
    int has_list_append = 0;

    for (Py_ssize_t i = 0; i < n; ) {
#if EPONA_PY_311
        uint8_t raw_op = (uint8_t)_Py_OPCODE(units[i]);
        uint8_t raw_arg = (uint8_t)_Py_OPARG(units[i]);
#else
        uint8_t raw_op = units[i].op.code;
        uint8_t raw_arg = units[i].op.arg;
#endif
#ifdef MIN_INSTRUMENTED_OPCODE
        if (EPONA_UNLIKELY(raw_op >= MIN_INSTRUMENTED_OPCODE)) {
            /* Conservative when code is actively instrumented by sys.monitoring. */
            *out_has_loop = 1;
            return 1;
        }
#endif
        uint8_t op = _PyOpcode_Deopt[raw_op];
#ifdef EXTENDED_ARG
        if (op == EXTENDED_ARG) {
            ext_arg = (ext_arg << 8) | raw_arg;
            i++;
            continue;
        }
#endif
        uint32_t full_arg = (ext_arg << 8) | raw_arg;
        ext_arg = 0;

#ifdef FOR_ITER
        if (op == FOR_ITER) has_loop = 1;
#endif
#ifdef JUMP_BACKWARD
        if (op == JUMP_BACKWARD) has_loop = 1;
#endif
#ifdef JUMP_BACKWARD_NO_INTERRUPT
        if (op == JUMP_BACKWARD_NO_INTERRUPT) has_loop = 1;
#endif
#ifdef LIST_APPEND
        if (op == LIST_APPEND) has_list_append = 1;
#endif

        if (!has_exctab) {
            if (!supported_opcodes[op]) {
                return epona_screen_reject(detail, "opcode", op, NULL);
            }
#ifdef LOAD_ATTR
            if (op == LOAD_ATTR) {
                Py_ssize_t idx = EPONA_PY_311 ? (Py_ssize_t)full_arg : (Py_ssize_t)(full_arg >> 1);
                PyObject *name = idx >= 0 && idx < nnames ? PyTuple_GET_ITEM(names, idx) : NULL;
                if (!name || !epona_is_supported_attr_name(name)) {
                    return epona_screen_reject(detail, "attribute", op, name);
                }
            }
#endif
#ifdef LOAD_METHOD
            if (op == LOAD_METHOD) {
                Py_ssize_t idx = (Py_ssize_t)full_arg;
                PyObject *name = idx >= 0 && idx < nnames ? PyTuple_GET_ITEM(names, idx) : NULL;
                if (!name || !epona_is_supported_attr_name(name)) {
                    return epona_screen_reject(detail, "attribute", op, name);
                }
            }
#endif
        }

        i += 1 + _PyOpcode_Caches[op];
    }

    if (has_exctab && !has_list_append) {
        return epona_screen_reject(detail, "exception_table", -1, NULL);
    }
    *out_has_loop = has_loop;
    return 1;
}

static inline int epona_code_static_screen(PyCodeObject *code,
                                          const uint8_t supported_opcodes[256], int *out_has_loop) {
    return epona_code_static_screen_detail(code, supported_opcodes, out_has_loop, NULL);
}

/* A cheap admission filter. The typed frontend proves the rest of the path. */
static inline int epona_object_lookup_candidate(PyCodeObject *code) {
#if EPONA_PY_312
    if (code->co_argcount != 2 || code->co_kwonlyargcount || code->co_ncellvars ||
        code->co_nfreevars || code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                         CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS) ||
        PyBytes_GET_SIZE(code->co_exceptiontable) || Py_SIZE(code) > 256) return 0;

    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    const int attribute = 2;
    const int key = attribute + 1 + _PyOpcode_Caches[LOAD_ATTR];
    if (Py_SIZE(code) <= key + 1 || _PyOpcode_Deopt[units[0].op.code] != RESUME ||
        _PyOpcode_Deopt[units[1].op.code] != LOAD_FAST || units[1].op.arg != 0 ||
        _PyOpcode_Deopt[units[attribute].op.code] != LOAD_ATTR || (units[attribute].op.arg & 1)) return 0;
    uint8_t next = _PyOpcode_Deopt[units[key].op.code];
    if (next == LOAD_FAST && units[key].op.arg == 1 &&
        _PyOpcode_Deopt[units[key + 1].op.code] == BINARY_SUBSCR) return 1;
    if (next == LOAD_ATTR && (units[key].op.arg & 1)) {
        Py_ssize_t name_index = units[key].op.arg >> 1;
        if (name_index >= PyTuple_GET_SIZE(code->co_names)) return 0;
        PyObject *name = PyTuple_GET_ITEM(code->co_names, name_index);
        return PyUnicode_CheckExact(name) && PyUnicode_IS_ASCII(name) &&
               PyUnicode_GET_LENGTH(name) == 3 && memcmp(PyUnicode_1BYTE_DATA(name), "get", 3) == 0;
    }
    return 0;
#else
    (void)code;
    return 0;
#endif
}

static inline int epona_code_has_sum_name(PyCodeObject *code) {
    PyObject *names = code->co_names;
    if (!names || !PyTuple_Check(names)) return 0;
    Py_ssize_t n = PyTuple_GET_SIZE(names);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *nm = PyTuple_GET_ITEM(names, i);
        if (nm && PyUnicode_CheckExact(nm) && PyUnicode_IS_ASCII(nm) &&
            PyUnicode_GET_LENGTH(nm) == 3 &&
            memcmp(PyUnicode_1BYTE_DATA(nm), "sum", 3) == 0) {
            return 1;
        }
    }
    return 0;
}

/* Only the enclosing function is a candidate. Never hook generator frames.
 * The complete matcher checks the child including its capture slots and
 * exception cleanup before allowing any substitution. */
static inline int epona_sum_generator(PyCodeObject *code) {
#if EPONA_HAS_FUNC_WATCHERS
    if (code->co_argcount > 8 || code->co_kwonlyargcount ||
        code->co_nfreevars > 4 || Py_SIZE(code) > 256 || PyTuple_GET_SIZE(code->co_names) > 4 ||
        code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE |
                          CO_VARARGS | CO_VARKEYWORDS) ||
        PyTuple_GET_SIZE(code->co_consts) < 1 || PyTuple_GET_SIZE(code->co_consts) > 8) return 0;
    /* 3.14 can omit the leading None from the constant pool. */
    PyObject *child = PyTuple_GET_ITEM(code->co_consts, 0);
    if (!PyCode_Check(child) && PyTuple_GET_SIZE(code->co_consts) > 1)
        child = PyTuple_GET_ITEM(code->co_consts, 1);
    if (!PyCode_Check(child) && PyTuple_GET_SIZE(code->co_consts) > 2)
        child = PyTuple_GET_ITEM(code->co_consts, 2);
    return PyCode_Check(child) && (((PyCodeObject *)child)->co_flags & CO_GENERATOR) &&
           Py_SIZE((PyCodeObject *)child) <= 128 && epona_code_has_sum_name(code);
#else
    (void)code;
    return 0;
#endif
}

/* Selective cold admission filter for prefix scans, tree range queries,
 * associative monoid reductions, relational group-by, and fused materialization. */
static inline int epona_scan_relational_candidate(PyCodeObject *code) {
    if ((code->co_argcount != 1 && code->co_argcount != 2) ||
        code->co_kwonlyargcount || code->co_ncellvars || code->co_nfreevars ||
        (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                           CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS)) ||
        Py_SIZE(code) > 128) {
        return 0;
    }
    if (code->co_name && PyUnicode_Check(code->co_name) &&
        PyUnicode_GET_LENGTH(code->co_name) > 0 && PyUnicode_READ_CHAR(code->co_name, 0) == '<') {
        return 0;
    }
    PyObject *names = code->co_names;
    Py_ssize_t nnames = (names && PyTuple_Check(names)) ? PyTuple_GET_SIZE(names) : 0;
    if (nnames > 2) return 0;
    int has_get = 0;
    for (Py_ssize_t i = 0; i < nnames; i++) {
        PyObject *nm = PyTuple_GET_ITEM(names, i);
        if (!nm || !PyUnicode_CheckExact(nm) || !PyUnicode_IS_ASCII(nm)) return 0;
        Py_ssize_t len = PyUnicode_GET_LENGTH(nm);
        const char *s = (const char *)PyUnicode_1BYTE_DATA(nm);
        int ok = 0;
        if (len == 3) {
            if (memcmp(s, "get", 3) == 0) { ok = 1; has_get = 1; }
            else if (memcmp(s, "sum", 3) == 0 || memcmp(s, "min", 3) == 0 ||
                     memcmp(s, "max", 3) == 0 || memcmp(s, "zip", 3) == 0) { ok = 1; }
        } else if (len == 6 && memcmp(s, "append", 6) == 0) {
            ok = 1;
        }
        if (!ok) return 0;
    }
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    Py_ssize_t n = Py_SIZE(code);
    int loops = 0, has_build_map = 0, has_store_subscr = 0;
    for (Py_ssize_t i = 0; i < n; ) {
#if EPONA_PY_311
        uint8_t op = _PyOpcode_Deopt[_Py_OPCODE(units[i])];
#else
        uint8_t op = _PyOpcode_Deopt[units[i].op.code];
#endif
#ifdef FOR_ITER
        if (op == FOR_ITER) loops++;
#endif
#ifdef BUILD_MAP
        if (op == BUILD_MAP) has_build_map = 1;
#endif
#ifdef STORE_SUBSCR
        if (op == STORE_SUBSCR) has_store_subscr = 1;
#endif
        i += 1 + _PyOpcode_Caches[op];
    }
    if (loops != 1) return 0;
    if (has_get || has_build_map) {
        return code->co_argcount == 1 && has_build_map && has_store_subscr;
    }
    return 1;
}

static inline int epona_groupby_candidate(PyCodeObject *code) {
    if (code->co_argcount != 1 || code->co_kwonlyargcount || code->co_ncellvars || code->co_nfreevars ||
        (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR |
                           CO_ITERABLE_COROUTINE | CO_VARARGS | CO_VARKEYWORDS)) ||
        Py_SIZE(code) > 96) {
        return 0;
    }
    PyObject *names = code->co_names;
    Py_ssize_t nnames = (names && PyTuple_Check(names)) ? PyTuple_GET_SIZE(names) : 0;
    if (nnames > 2) return 0;
    if (nnames >= 1) {
        int has_get = 0;
        for (Py_ssize_t i = 0; i < nnames; i++) {
            PyObject *nm = PyTuple_GET_ITEM(names, i);
            if (nm && PyUnicode_CheckExact(nm) && PyUnicode_IS_ASCII(nm) &&
                PyUnicode_GET_LENGTH(nm) == 3 && memcmp(PyUnicode_1BYTE_DATA(nm), "get", 3) == 0) {
                has_get = 1;
                break;
            }
        }
        if (!has_get) return 0;
    }
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    Py_ssize_t n = Py_SIZE(code);
    int loops = 0, has_build_map = 0, has_store_subscr = 0;
    for (Py_ssize_t i = 0; i < n; ) {
#if EPONA_PY_311
        uint8_t op = _PyOpcode_Deopt[_Py_OPCODE(units[i])];
#else
        uint8_t op = _PyOpcode_Deopt[units[i].op.code];
#endif
#ifdef FOR_ITER
        if (op == FOR_ITER) loops++;
#endif
#ifdef BUILD_MAP
        if (op == BUILD_MAP) has_build_map = 1;
#endif
#ifdef STORE_SUBSCR
        if (op == STORE_SUBSCR) has_store_subscr = 1;
#endif
        i += 1 + _PyOpcode_Caches[op];
    }
    return loops == 1 && has_build_map && has_store_subscr;
}
#endif /* EPONA_DEFINE_OPCODE_TABLES */

#endif /* EPONA_PY_FRAME_ADAPTER_H */
