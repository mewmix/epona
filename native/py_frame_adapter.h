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
#if PY_VERSION_HEX >= 0x030E0000
#  include <internal/pycore_interpframe.h>
#  include <internal/pycore_instruments.h>
#  include <internal/pycore_stackref.h>
#  include <internal/pycore_tstate.h>
#else
#  include <internal/pycore_frame.h>
#endif
#include <internal/pycore_interp.h>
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

/* PyDict_Watch / PyType_Watch were introduced in CPython 3.12. */
#define EPONA_HAS_WATCHERS (PY_VERSION_HEX >= 0x030C0000)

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

#endif /* EPONA_PY_FRAME_ADAPTER_H */
