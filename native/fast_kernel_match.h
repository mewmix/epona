#ifndef EPONA_FAST_KERNEL_MATCH_H
#define EPONA_FAST_KERNEL_MATCH_H

/* Pure-C Call-1 structural recognizer and version-specific fast kernels for _epona_hook.
 *
 * Matches provably pure, compiler-free structural kernels directly from CPython 3.11-3.15
 * bytecode in ~1-2 microseconds with ZERO Python imports (no lifter/dis/kernel_matcher).
 * Every match validates the entire code object (every instruction, jump target, local slot,
 * constant, exception table, and globals/builtins identity) and installs the exact same
 * DictEpoch and argument-type guards used by Tier 3.
 */

static ZaCtxNativeFn g_core_affine_plan_fn = NULL;
static PyObject *g_core_affine_fn_cap = NULL;
static PyObject *g_builtin_sum_ref = NULL;

static inline int epona_add_i64_checked(int64_t a, int64_t b, int64_t *out) {
#if defined(__GNUC__) || defined(__clang__)
    return !__builtin_add_overflow(a, b, out);
#else
    if ((b > 0 && a > INT64_MAX - b) || (b < 0 && a < INT64_MIN - b)) {
        return 0;
    }
    *out = a + b;
    return 1;
#endif
}

static void release_owned_ctx_capsule(PyObject *cap) {
    void *ptr = PyCapsule_GetPointer(cap, "epona.owned_ctx");
    free(ptr);
}

static ZaCtxNativeFn ensure_core_affine_plan_fn(void) {
    if (EPONA_LIKELY(g_core_affine_plan_fn != NULL)) {
        return g_core_affine_plan_fn;
    }
    PyObject *mod_name = PyUnicode_FromString("epona._epona_core");
    if (!mod_name) {
        PyErr_Clear();
        return NULL;
    }
    PyObject *core_mod = PyImport_GetModule(mod_name);
    Py_DECREF(mod_name);
    if (!core_mod) {
        if (PyErr_Occurred()) PyErr_Clear();
        return NULL;
    }
    g_active_callbacks++;
    tls_in_hook_callback = 1;
    PyObject *cap = PyObject_CallMethod(core_mod, "get_direct_kernel", "s", "affine_plan_fn");
    tls_in_hook_callback = 0;
    g_active_callbacks--;
    Py_DECREF(core_mod);
    if (!cap) {
        PyErr_Clear();
        return NULL;
    }
    if (PyCapsule_IsValid(cap, "epona.ctx_fn_ptr")) {
        void *fn = PyCapsule_GetPointer(cap, "epona.ctx_fn_ptr");
        if (fn != NULL) {
            Py_XDECREF(g_core_affine_fn_cap);
            g_core_affine_fn_cap = cap;
            g_core_affine_plan_fn = (ZaCtxNativeFn)fn;
            return g_core_affine_plan_fn;
        }
    }
    Py_DECREF(cap);
    if (PyErr_Occurred()) PyErr_Clear();
    return NULL;
}

static PyObject *ensure_builtin_sum_ref(void) {
    if (EPONA_LIKELY(g_builtin_sum_ref != NULL)) {
        return g_builtin_sum_ref;
    }
    PyObject *bi = PyEval_GetBuiltins();
    if (bi && PyDict_Check(bi)) {
        PyObject *s = PyDict_GetItemString(bi, "sum");
        if (s != NULL && PyCFunction_Check(s)) {
            g_builtin_sum_ref = Py_NewRef(s);
        }
    }
    return g_builtin_sum_ref;
}

/* =========================================================================
 * Version-Specific Fast Direct C-ABI Kernels
 * ========================================================================= */

static const ZaAffinePlan k_range_sum_0_plan = {
    .lit = {0, 0, 1, 1, 0, 0, 0},
    .arg_idx = {-1, 0, -1, -1, -1, -1, -1},
    .has_divisor = 0,
};

static PyObject *za_fast_range_sum_0_c(
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    if (EPONA_UNLIKELY(nargs != 1)) {
        *guard_failed = 1;
        return NULL;
    }
    int64_t n = 0;
    if (EPONA_UNLIKELY(!epona_extract_i64_fast(args[0], &n))) {
        *guard_failed = 1;
        return NULL;
    }
    if (n <= 0) {
        return PyLong_FromLong(0);
    }
    if (EPONA_LIKELY(n <= 4294967296LL)) {
        uint64_t u = (uint64_t)n;
        uint64_t res = (u & 1ULL) ? (u * ((u - 1ULL) >> 1)) : ((u >> 1) * (u - 1ULL));
        return PyLong_FromLongLong((long long)res);
    }
    ZaCtxNativeFn core_fn = ensure_core_affine_plan_fn();
    if (core_fn != NULL) {
        return core_fn(&k_range_sum_0_plan, args, nargs, globals, guard_failed);
    }
    *guard_failed = 1;
    return NULL;
}

static inline int eval_plan_op_fast(
    const ZaAffinePlan *plan,
    int slot,
    PyObject *const *args,
    Py_ssize_t nargs,
    int64_t *out
) {
    int8_t idx = plan->arg_idx[slot];
    if (idx < 0) {
        *out = plan->lit[slot];
        return 1;
    }
    if (EPONA_UNLIKELY((Py_ssize_t)idx >= nargs)) {
        return 0;
    }
    return epona_extract_i64_fast(args[idx], out);
}

static PyObject *za_fast_affine_plan_c(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    const ZaAffinePlan *plan = (const ZaAffinePlan *)ctx;
    if (plan->has_divisor != 0) {
        ZaCtxNativeFn core_fn = ensure_core_affine_plan_fn();
        if (EPONA_LIKELY(core_fn != NULL)) {
            return core_fn(plan, args, nargs, globals, guard_failed);
        }
        *guard_failed = 1;
        return NULL;
    }

    int64_t start, stop, step, scale, bias, seed;
    if (EPONA_UNLIKELY(
            !eval_plan_op_fast(plan, 0, args, nargs, &start) ||
            !eval_plan_op_fast(plan, 1, args, nargs, &stop) ||
            !eval_plan_op_fast(plan, 2, args, nargs, &step))) {
        *guard_failed = 1;
        return NULL;
    }
    if (EPONA_UNLIKELY(step == 0 || (step > 0 && start >= stop) || (step < 0 && start <= stop))) {
        *guard_failed = 1;
        return NULL;
    }
    if (EPONA_UNLIKELY(
            !eval_plan_op_fast(plan, 3, args, nargs, &scale) ||
            !eval_plan_op_fast(plan, 4, args, nargs, &bias) ||
            !eval_plan_op_fast(plan, 5, args, nargs, &seed))) {
        *guard_failed = 1;
        return NULL;
    }

    /* Fast overflow-free 64-bit box:
     * |start|, |stop|, |scale| <= 2^20, |bias| <= 2^35, |seed| <= 2^55.
     * Then count <= 2^21, |indices| <= 2^41, |indices*scale| <= 2^61,
     * |count*bias| <= 2^56, total <= 2^61 + 2^56 + 2^55 < 2^62 < INT64_MAX. */
    const int64_t LIM20 = (1LL << 20);
    const int64_t LIM35 = (1LL << 35);
    const int64_t LIM55 = (1LL << 55);
    if (EPONA_LIKELY(
            start >= -LIM20 && start <= LIM20 &&
            stop >= -LIM20 && stop <= LIM20 &&
            scale >= -LIM20 && scale <= LIM20 &&
            bias >= -LIM35 && bias <= LIM35 &&
            seed >= -LIM55 && seed <= LIM55)) {
        int64_t dist = (step > 0) ? (stop - start) : (start - stop);
        int64_t stride = (step > 0) ? step : -step;
        int64_t count = (dist - 1) / stride + 1;
        int64_t last = start + (count - 1) * step;
        int64_t endpoints = start + last;
        int64_t indices = ((count & 1LL) == 0) ? ((count >> 1) * endpoints) : (count * (endpoints >> 1));
        int64_t total = seed + indices * scale + count * bias;
        return PyLong_FromLongLong((long long)total);
    }

    ZaCtxNativeFn core_fn = ensure_core_affine_plan_fn();
    if (EPONA_LIKELY(core_fn != NULL)) {
        return core_fn(plan, args, nargs, globals, guard_failed);
    }
    *guard_failed = 1;
    return NULL;
}

static PyObject *za_fast_sum_seq_i64(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (EPONA_UNLIKELY(nargs != 1)) {
        *guard_failed = 1;
        return NULL;
    }
    PyObject *seq = args[0];
    PyTypeObject *tp = Py_TYPE(seq);
    PyObject *const *items = NULL;
    Py_ssize_t n = 0;
    if (tp == &PyList_Type) {
        n = PyList_GET_SIZE(seq);
        items = ((PyListObject *)seq)->ob_item;
    } else if (tp == &PyTuple_Type) {
        n = PyTuple_GET_SIZE(seq);
        items = ((PyTupleObject *)seq)->ob_item;
    } else {
        *guard_failed = 1;
        return NULL;
    }
    int64_t acc = ctx ? *(const int64_t *)ctx : 0;
    if (n == 0) {
        return PyLong_FromLongLong((long long)acc);
    }

#if PY_VERSION_HEX >= 0x030C0000
    /* Chunked compact-int accumulation: each compact int satisfies |v| < 2^30,
     * so summing up to 2^20 compact ints has |chunk_sum| < 2^50 (overflow-free). */
    Py_ssize_t i = 0;
    while (i < n) {
        Py_ssize_t end = i + (1 << 20);
        if (end > n) end = n;
        int64_t chunk_sum = 0;
        for (; i < end; i++) {
            PyObject *item = items[i];
            if (EPONA_UNLIKELY(Py_TYPE(item) != &PyLong_Type)) {
                *guard_failed = 1;
                return NULL;
            }
            const PyLongObject *lo = (const PyLongObject *)item;
            if (EPONA_LIKELY(PyUnstable_Long_IsCompact(lo))) {
                chunk_sum += (int64_t)PyUnstable_Long_CompactValue(lo);
            } else {
                if (EPONA_UNLIKELY(!epona_add_i64_checked(acc, chunk_sum, &acc))) {
                    *guard_failed = 1;
                    return NULL;
                }
                chunk_sum = 0;
                int ov = 0;
                long long v = PyLong_AsLongLongAndOverflow(item, &ov);
                if (EPONA_UNLIKELY(ov != 0 || (v == -1 && PyErr_Occurred()))) {
                    if (PyErr_Occurred()) PyErr_Clear();
                    *guard_failed = 1;
                    return NULL;
                }
                if (EPONA_UNLIKELY(!epona_add_i64_checked(acc, (int64_t)v, &acc))) {
                    *guard_failed = 1;
                    return NULL;
                }
            }
        }
        if (EPONA_UNLIKELY(!epona_add_i64_checked(acc, chunk_sum, &acc))) {
            *guard_failed = 1;
            return NULL;
        }
    }
#else
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = items[i];
        if (EPONA_UNLIKELY(Py_TYPE(item) != &PyLong_Type)) {
            *guard_failed = 1;
            return NULL;
        }
        int ov = 0;
        long long v = PyLong_AsLongLongAndOverflow(item, &ov);
        if (EPONA_UNLIKELY(ov != 0 || (v == -1 && PyErr_Occurred()))) {
            if (PyErr_Occurred()) PyErr_Clear();
            *guard_failed = 1;
            return NULL;
        }
        if (EPONA_UNLIKELY(!epona_add_i64_checked(acc, (int64_t)v, &acc))) {
            *guard_failed = 1;
            return NULL;
        }
    }
#endif
    return PyLong_FromLongLong((long long)acc);
}

static PyObject *za_fast_sum_seq_f64(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (EPONA_UNLIKELY(nargs != 1)) {
        *guard_failed = 1;
        return NULL;
    }
    PyObject *seq = args[0];
    PyTypeObject *tp = Py_TYPE(seq);
    PyObject *const *items = NULL;
    Py_ssize_t n = 0;
    if (tp == &PyList_Type) {
        n = PyList_GET_SIZE(seq);
        items = ((PyListObject *)seq)->ob_item;
    } else if (tp == &PyTuple_Type) {
        n = PyTuple_GET_SIZE(seq);
        items = ((PyTupleObject *)seq)->ob_item;
    } else {
        *guard_failed = 1;
        return NULL;
    }
    double acc = ctx ? *(const double *)ctx : 0.0;
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = items[i];
        if (EPONA_UNLIKELY(Py_TYPE(item) != &PyFloat_Type)) {
            *guard_failed = 1;
            return NULL;
        }
        acc += PyFloat_AS_DOUBLE(item);
    }
    return PyFloat_FromDouble(acc);
}

/* =========================================================================
 * Version-Portable Bytecode Normalizer & Exact Structural Matcher
 * ========================================================================= */

typedef enum {
    FOP_LOAD_FAST = 1,
    FOP_STORE_FAST,
    FOP_LOAD_CONST,
    FOP_LOAD_SMALL_INT,
    FOP_LOAD_GLOBAL,
    FOP_CALL,
    FOP_GET_ITER,
    FOP_FOR_ITER,
    FOP_JUMP_BACKWARD,
    FOP_BINARY_OP,
    FOP_RETURN_VALUE,
} FastOp;

typedef struct {
    uint8_t op;
    int32_t arg;
    Py_ssize_t unit_pos;
    Py_ssize_t end_unit;
    Py_ssize_t target_unit;
} FastInst;

#define MAX_FAST_INSTS 48

static int normalize_code_for_fast_match(PyCodeObject *code, FastInst out[MAX_FAST_INSTS], int *out_count) {
    if (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE |
                          CO_VARARGS | CO_VARKEYWORDS)) {
        return 0;
    }
    if (code->co_argcount < 1 || code->co_argcount > 8 ||
        code->co_kwonlyargcount != 0 || code->co_nfreevars != 0 || code->co_ncellvars != 0) {
        return 0;
    }
    if (code->co_exceptiontable != NULL && PyBytes_Check(code->co_exceptiontable) &&
        PyBytes_GET_SIZE(code->co_exceptiontable) > 0) {
        return 0;
    }

    Py_ssize_t n = Py_SIZE(code);
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    uint32_t ext_arg = 0;
    int cnt = 0;
    int prev_was_end_for = 0;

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
            return 0;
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
        Py_ssize_t step = 1 + _PyOpcode_Caches[op];
        Py_ssize_t end_u = i + step;

        int was_end_for = prev_was_end_for;
        prev_was_end_for = 0;

        switch (op) {
#ifdef END_FOR
            case END_FOR:
                prev_was_end_for = 1;
                break;
#endif
#ifdef POP_TOP
            case POP_TOP:
                if (!was_end_for) return 0;
                break;
#endif
#ifdef RESUME
            case RESUME:
#endif
#ifdef NOP
            case NOP:
#endif
#ifdef CACHE
            case CACHE:
#endif
#ifdef PRECALL
            case PRECALL:
#endif
#ifdef POP_ITER
            case POP_ITER:
#endif
                break;

#ifdef LOAD_FAST
            case LOAD_FAST:
#endif
#ifdef LOAD_FAST_CHECK
            case LOAD_FAST_CHECK:
#endif
#ifdef LOAD_FAST_BORROW
            case LOAD_FAST_BORROW:
#endif
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_LOAD_FAST, (int32_t)full_arg, i, end_u, -1};
                break;

#ifdef LOAD_FAST_LOAD_FAST
            case LOAD_FAST_LOAD_FAST:
#endif
#ifdef LOAD_FAST_BORROW_LOAD_FAST_BORROW
            case LOAD_FAST_BORROW_LOAD_FAST_BORROW:
#endif
                if (cnt + 2 > MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_LOAD_FAST, (int32_t)(full_arg >> 4), i, end_u, -1};
                out[cnt++] = (FastInst){FOP_LOAD_FAST, (int32_t)(full_arg & 15u), i, end_u, -1};
                break;

#ifdef STORE_FAST
            case STORE_FAST:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_STORE_FAST, (int32_t)full_arg, i, end_u, -1};
                break;
#endif
#ifdef STORE_FAST_LOAD_FAST
            case STORE_FAST_LOAD_FAST:
                if (cnt + 2 > MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_STORE_FAST, (int32_t)(full_arg >> 4), i, end_u, -1};
                out[cnt++] = (FastInst){FOP_LOAD_FAST, (int32_t)(full_arg & 15u), i, end_u, -1};
                break;
#endif
#ifdef STORE_FAST_STORE_FAST
            case STORE_FAST_STORE_FAST:
                if (cnt + 2 > MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_STORE_FAST, (int32_t)(full_arg >> 4), i, end_u, -1};
                out[cnt++] = (FastInst){FOP_STORE_FAST, (int32_t)(full_arg & 15u), i, end_u, -1};
                break;
#endif
#ifdef LOAD_CONST
            case LOAD_CONST:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_LOAD_CONST, (int32_t)full_arg, i, end_u, -1};
                break;
#endif
#ifdef LOAD_SMALL_INT
            case LOAD_SMALL_INT:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_LOAD_SMALL_INT, (int32_t)full_arg, i, end_u, -1};
                break;
#endif
#ifdef LOAD_GLOBAL
            case LOAD_GLOBAL:
                if ((full_arg & 1u) == 0) return 0; /* require push_null form for direct CALL */
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_LOAD_GLOBAL, (int32_t)(full_arg >> 1), i, end_u, -1};
                break;
#endif
#ifdef CALL
            case CALL:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_CALL, (int32_t)full_arg, i, end_u, -1};
                break;
#endif
#ifdef GET_ITER
            case GET_ITER:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_GET_ITER, 0, i, end_u, -1};
                break;
#endif
#ifdef FOR_ITER
            case FOR_ITER:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_FOR_ITER, (int32_t)full_arg, i, end_u, end_u + (Py_ssize_t)full_arg};
                break;
#endif
#ifdef JUMP_BACKWARD
            case JUMP_BACKWARD:
#endif
#ifdef JUMP_BACKWARD_NO_INTERRUPT
            case JUMP_BACKWARD_NO_INTERRUPT:
#endif
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_JUMP_BACKWARD, (int32_t)full_arg, i, end_u, end_u - (Py_ssize_t)full_arg};
                break;
#ifdef BINARY_OP
            case BINARY_OP:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_BINARY_OP, (int32_t)full_arg, i, end_u, -1};
                break;
#endif
#ifdef RETURN_VALUE
            case RETURN_VALUE:
                if (cnt >= MAX_FAST_INSTS) return 0;
                out[cnt++] = (FastInst){FOP_RETURN_VALUE, 0, i, end_u, -1};
                break;
#endif
            default:
                return 0;
        }
        i = end_u;
    }
    *out_count = cnt;
    return cnt > 0;
}

static inline int fast_name_equals(PyCodeObject *code, int32_t name_idx, const char *lit, Py_ssize_t lit_len) {
    PyObject *names = code->co_names;
    if (!names || !PyTuple_Check(names) || name_idx < 0 || name_idx >= PyTuple_GET_SIZE(names)) {
        return 0;
    }
    PyObject *nm = PyTuple_GET_ITEM(names, name_idx);
    if (!nm || !PyUnicode_CheckExact(nm) || !PyUnicode_IS_ASCII(nm)) {
        return 0;
    }
    return PyUnicode_GET_LENGTH(nm) == lit_len && memcmp(PyUnicode_1BYTE_DATA(nm), lit, (size_t)lit_len) == 0;
}

typedef struct {
    int8_t arg_idx; /* -1 = literal, 0..7 = parameter slot */
    int64_t lit;
} FastOpnd;

static inline int fast_inst_to_i64_opnd(PyCodeObject *code, const FastInst *ins, int nargs, FastOpnd *out) {
    if (ins->op == FOP_LOAD_SMALL_INT) {
        out->arg_idx = -1;
        out->lit = (int64_t)ins->arg;
        return 1;
    }
    if (ins->op == FOP_LOAD_CONST) {
        PyObject *consts = code->co_consts;
        if (!consts || !PyTuple_Check(consts) || ins->arg < 0 || ins->arg >= PyTuple_GET_SIZE(consts)) {
            return 0;
        }
        PyObject *c = PyTuple_GET_ITEM(consts, ins->arg);
        int64_t v = 0;
        if (!epona_extract_i64_fast(c, &v)) return 0;
        out->arg_idx = -1;
        out->lit = v;
        return 1;
    }
    if (ins->op == FOP_LOAD_FAST && ins->arg >= 0 && ins->arg < nargs) {
        out->arg_idx = (int8_t)ins->arg;
        out->lit = 0;
        return 1;
    }
    return 0;
}

typedef enum {
    FV_NONE = 0,
    FV_OPND,
    FV_INDEX,
    FV_ACC,
    FV_AFFINE,
    FV_FLOOR,
    FV_ACC_UPDATED,
} FastValKind;

typedef struct {
    FastValKind kind;
    FastOpnd opnd;    /* for FV_OPND */
    FastOpnd scale;   /* for FV_AFFINE, FV_FLOOR, FV_ACC_UPDATED */
    FastOpnd bias;    /* for FV_AFFINE, FV_FLOOR, FV_ACC_UPDATED */
    FastOpnd divisor; /* for FV_FLOOR, FV_ACC_UPDATED */
    uint8_t has_div;  /* for FV_ACC_UPDATED */
} FastSymVal;

static inline int promote_to_affine(const FastSymVal *v, FastOpnd *scale, FastOpnd *bias) {
    if (v->kind == FV_INDEX) {
        *scale = (FastOpnd){-1, 1};
        *bias = (FastOpnd){-1, 0};
        return 1;
    }
    if (v->kind == FV_OPND) {
        *scale = (FastOpnd){-1, 0};
        *bias = v->opnd;
        return 1;
    }
    if (v->kind == FV_AFFINE) {
        *scale = v->scale;
        *bias = v->bias;
        return 1;
    }
    return 0;
}

static inline int is_zero_opnd(const FastOpnd *o) {
    return o->arg_idx < 0 && o->lit == 0;
}

/* Match affine / Euclidean floor-sum range loop into ZaAffinePlan. */
static int match_fast_affine_range(
    PyCodeObject *code,
    const FastInst *insts,
    int cnt,
    ZaAffinePlan *out_plan,
    int *out_is_range_sum_0
) {
    int nargs = code->co_argcount;
    *out_is_range_sum_0 = 0;
    if (cnt < 12) return 0;

    /* Pattern header:
     * 0: LOAD(seed)
     * 1: STORE_FAST(acc_slot)
     * 2: LOAD_GLOBAL("range")
     * 3..3+rargs-1: 1..3 range args
     * 3+rargs: CALL(rargs)
     * 4+rargs: GET_ITER
     * 5+rargs: FOR_ITER
     * 6+rargs: STORE_FAST(idx_slot)
     */
    FastOpnd seed;
    if (!fast_inst_to_i64_opnd(code, &insts[0], nargs, &seed)) return 0;
    if (insts[1].op != FOP_STORE_FAST) return 0;
    int acc_slot = insts[1].arg;
    if (acc_slot < nargs) return 0; /* do not mutate parameter slots */

    if (insts[2].op != FOP_LOAD_GLOBAL || !fast_name_equals(code, insts[2].arg, "range", 5)) {
        return 0;
    }

    int call_pos = -1;
    for (int rargs = 1; rargs <= 3; rargs++) {
        int p = 3 + rargs;
        if (p + 3 < cnt && insts[p].op == FOP_CALL && insts[p].arg == rargs) {
            call_pos = p;
            break;
        }
    }
    if (call_pos < 0) return 0;
    int rargs = call_pos - 3;

    FastOpnd start = {-1, 0};
    FastOpnd stop = {-1, 0};
    FastOpnd step = {-1, 1};
    if (rargs == 1) {
        if (!fast_inst_to_i64_opnd(code, &insts[3], nargs, &stop)) return 0;
    } else if (rargs == 2) {
        if (!fast_inst_to_i64_opnd(code, &insts[3], nargs, &start)) return 0;
        if (!fast_inst_to_i64_opnd(code, &insts[4], nargs, &stop)) return 0;
    } else {
        if (!fast_inst_to_i64_opnd(code, &insts[3], nargs, &start)) return 0;
        if (!fast_inst_to_i64_opnd(code, &insts[4], nargs, &stop)) return 0;
        if (!fast_inst_to_i64_opnd(code, &insts[5], nargs, &step)) return 0;
    }

    int gi_pos = call_pos + 1;
    int fi_pos = call_pos + 2;
    int st_idx_pos = call_pos + 3;
    if (st_idx_pos + 5 >= cnt) return 0;
    if (insts[gi_pos].op != FOP_GET_ITER ||
        insts[fi_pos].op != FOP_FOR_ITER ||
        insts[st_idx_pos].op != FOP_STORE_FAST) {
        return 0;
    }
    int idx_slot = insts[st_idx_pos].arg;
    if (idx_slot < nargs || idx_slot == acc_slot) return 0;

    /* Tail must be: STORE_FAST(acc_slot), JUMP_BACKWARD(->FOR_ITER), LOAD_FAST(acc_slot), RETURN_VALUE */
    int ret_pos = cnt - 1;
    int load_ret_pos = cnt - 2;
    int jb_pos = cnt - 3;
    int st_acc_pos = cnt - 4;
    if (st_acc_pos <= st_idx_pos) return 0;
    if (insts[ret_pos].op != FOP_RETURN_VALUE ||
        insts[load_ret_pos].op != FOP_LOAD_FAST || insts[load_ret_pos].arg != acc_slot ||
        insts[jb_pos].op != FOP_JUMP_BACKWARD ||
        insts[st_acc_pos].op != FOP_STORE_FAST || insts[st_acc_pos].arg != acc_slot) {
        return 0;
    }
    if (insts[jb_pos].target_unit != insts[fi_pos].unit_pos ||
        insts[fi_pos].target_unit != insts[jb_pos].end_unit) {
        return 0;
    }

    /* Symbolic stack evaluation of body instructions [st_idx_pos + 1 .. st_acc_pos - 1] */
    FastSymVal stk[16];
    int sp = 0;
    for (int p = st_idx_pos + 1; p < st_acc_pos; p++) {
        const FastInst *ins = &insts[p];
        if (ins->op == FOP_LOAD_FAST) {
            if (sp >= 16) return 0;
            FastSymVal v;
            memset(&v, 0, sizeof(v));
            if (ins->arg == acc_slot) {
                v.kind = FV_ACC;
            } else if (ins->arg == idx_slot) {
                v.kind = FV_INDEX;
            } else if (ins->arg >= 0 && ins->arg < nargs) {
                v.kind = FV_OPND;
                v.opnd = (FastOpnd){(int8_t)ins->arg, 0};
            } else {
                return 0;
            }
            stk[sp++] = v;
        } else if (ins->op == FOP_LOAD_CONST || ins->op == FOP_LOAD_SMALL_INT) {
            if (sp >= 16) return 0;
            FastSymVal v;
            memset(&v, 0, sizeof(v));
            v.kind = FV_OPND;
            if (!fast_inst_to_i64_opnd(code, ins, nargs, &v.opnd)) return 0;
            stk[sp++] = v;
        } else if (ins->op == FOP_BINARY_OP) {
            if (sp < 2) return 0;
            FastSymVal rhs = stk[--sp];
            FastSymVal lhs = stk[--sp];
            FastSymVal res;
            memset(&res, 0, sizeof(res));
            int nb = ins->arg;
            if (nb == 5) { /* NB_MULTIPLY */
                if (lhs.kind == FV_OPND && rhs.kind == FV_INDEX) {
                    res.kind = FV_AFFINE;
                    res.scale = lhs.opnd;
                    res.bias = (FastOpnd){-1, 0};
                } else if (lhs.kind == FV_INDEX && rhs.kind == FV_OPND) {
                    res.kind = FV_AFFINE;
                    res.scale = rhs.opnd;
                    res.bias = (FastOpnd){-1, 0};
                } else {
                    return 0;
                }
            } else if (nb == 0 || nb == 13) { /* NB_ADD or NB_INPLACE_ADD */
                if (lhs.kind == FV_ACC || (nb == 0 && rhs.kind == FV_ACC)) {
                    const FastSymVal *term = (lhs.kind == FV_ACC) ? &rhs : &lhs;
                    res.kind = FV_ACC_UPDATED;
                    if (term->kind == FV_FLOOR) {
                        res.scale = term->scale;
                        res.bias = term->bias;
                        res.divisor = term->divisor;
                        res.has_div = 1;
                    } else if (promote_to_affine(term, &res.scale, &res.bias)) {
                        res.has_div = 0;
                    } else {
                        return 0;
                    }
                } else if (nb == 0 && lhs.kind == FV_AFFINE && is_zero_opnd(&lhs.bias) && rhs.kind == FV_OPND) {
                    res.kind = FV_AFFINE;
                    res.scale = lhs.scale;
                    res.bias = rhs.opnd;
                } else if (nb == 0 && rhs.kind == FV_AFFINE && is_zero_opnd(&rhs.bias) && lhs.kind == FV_OPND) {
                    res.kind = FV_AFFINE;
                    res.scale = rhs.scale;
                    res.bias = lhs.opnd;
                } else if (nb == 0 && lhs.kind == FV_INDEX && rhs.kind == FV_OPND) {
                    res.kind = FV_AFFINE;
                    res.scale = (FastOpnd){-1, 1};
                    res.bias = rhs.opnd;
                } else if (nb == 0 && rhs.kind == FV_INDEX && lhs.kind == FV_OPND) {
                    res.kind = FV_AFFINE;
                    res.scale = (FastOpnd){-1, 1};
                    res.bias = lhs.opnd;
                } else {
                    return 0;
                }
            } else if (nb == 2) { /* NB_FLOOR_DIVIDE */
                if (rhs.kind != FV_OPND) return 0;
                res.kind = FV_FLOOR;
                if (!promote_to_affine(&lhs, &res.scale, &res.bias)) return 0;
                res.divisor = rhs.opnd;
            } else {
                return 0;
            }
            stk[sp++] = res;
        } else {
            return 0;
        }
    }
    if (sp != 1 || stk[0].kind != FV_ACC_UPDATED) {
        return 0;
    }

    memset(out_plan, 0, sizeof(*out_plan));
    FastOpnd ops[7] = {
        start, stop, step, stk[0].scale, stk[0].bias, seed,
        stk[0].has_div ? stk[0].divisor : (FastOpnd){-1, 0}
    };
    for (int i = 0; i < 7; i++) {
        out_plan->arg_idx[i] = ops[i].arg_idx;
        out_plan->lit[i] = ops[i].lit;
    }
    out_plan->has_divisor = stk[0].has_div;

    if (nargs == 1 && !out_plan->has_divisor &&
        out_plan->arg_idx[0] == -1 && out_plan->lit[0] == 0 &&
        out_plan->arg_idx[1] == 0 &&
        out_plan->arg_idx[2] == -1 && out_plan->lit[2] == 1 &&
        out_plan->arg_idx[3] == -1 && out_plan->lit[3] == 1 &&
        out_plan->arg_idx[4] == -1 && out_plan->lit[4] == 0 &&
        out_plan->arg_idx[5] == -1 && out_plan->lit[5] == 0) {
        *out_is_range_sum_0 = 1;
    }
    return 1;
}

/* Match `return sum(xs)` -> 1 */
static int match_fast_builtin_sum(PyCodeObject *code, const FastInst *insts, int cnt) {
    if (code->co_argcount != 1 || cnt != 4) return 0;
    return insts[0].op == FOP_LOAD_GLOBAL && fast_name_equals(code, insts[0].arg, "sum", 3) &&
           insts[1].op == FOP_LOAD_FAST && insts[1].arg == 0 &&
           insts[2].op == FOP_CALL && insts[2].arg == 1 &&
           insts[3].op == FOP_RETURN_VALUE;
}

/* Match `s = init; for x in xs: s += x; return s`
 * Returns: 0=no match, 1=i64 init (*out_i64), 2=f64 init (*out_f64) */
static int match_fast_sum_loop(
    PyCodeObject *code,
    const FastInst *insts,
    int cnt,
    int64_t *out_i64,
    double *out_f64
) {
    if (code->co_argcount != 1 || cnt != 13) return 0;
    int init_kind = 0;
    if (insts[0].op == FOP_LOAD_SMALL_INT) {
        init_kind = 1;
        *out_i64 = (int64_t)insts[0].arg;
    } else if (insts[0].op == FOP_LOAD_CONST) {
        PyObject *consts = code->co_consts;
        if (!consts || !PyTuple_Check(consts) || insts[0].arg < 0 || insts[0].arg >= PyTuple_GET_SIZE(consts)) {
            return 0;
        }
        PyObject *c = PyTuple_GET_ITEM(consts, insts[0].arg);
        if (Py_TYPE(c) == &PyLong_Type) {
            if (!epona_extract_i64_fast(c, out_i64)) return 0;
            init_kind = 1;
        } else if (Py_TYPE(c) == &PyFloat_Type) {
            *out_f64 = PyFloat_AS_DOUBLE(c);
            init_kind = 2;
        } else {
            return 0;
        }
    } else {
        return 0;
    }

    if (insts[1].op != FOP_STORE_FAST) return 0;
    int acc_slot = insts[1].arg;
    if (acc_slot < 1) return 0;

    if (insts[2].op != FOP_LOAD_FAST || insts[2].arg != 0 ||
        insts[3].op != FOP_GET_ITER ||
        insts[4].op != FOP_FOR_ITER ||
        insts[5].op != FOP_STORE_FAST) {
        return 0;
    }
    int x_slot = insts[5].arg;
    if (x_slot < 1 || x_slot == acc_slot) return 0;

    if (insts[6].op != FOP_LOAD_FAST || insts[7].op != FOP_LOAD_FAST ||
        insts[8].op != FOP_BINARY_OP ||
        insts[9].op != FOP_STORE_FAST || insts[9].arg != acc_slot ||
        insts[10].op != FOP_JUMP_BACKWARD ||
        insts[11].op != FOP_LOAD_FAST || insts[11].arg != acc_slot ||
        insts[12].op != FOP_RETURN_VALUE) {
        return 0;
    }
    if (insts[10].target_unit != insts[4].unit_pos ||
        insts[4].target_unit != insts[10].end_unit) {
        return 0;
    }
    int nb = insts[8].arg;
    int a = insts[6].arg;
    int b = insts[7].arg;
    if (nb == 13) { /* NB_INPLACE_ADD: acc += x */
        if (!(a == acc_slot && b == x_slot)) return 0;
    } else if (nb == 0) { /* NB_ADD: acc + x or x + acc */
        if (!((a == acc_slot && b == x_slot) || (a == x_slot && b == acc_slot))) return 0;
    } else {
        return 0;
    }
    return init_kind;
}

/* Attempt Call-1 pure-C structural match & direct attachment.
 * Returns 1 if attached (meta->state == STATE_SPECIALIZED), 0 otherwise. */
static EPONA_COLD int za_try_fast_match_attach(
    PyCodeObject *code,
    CodeMeta *meta,
    PyObject *const *args,
    int nargs,
    PyObject *f_globals,
    PyObject *f_builtins
) {
    FastInst insts[MAX_FAST_INSTS];
    int cnt = 0;
    if (!normalize_code_for_fast_match(code, insts, &cnt)) {
        return 0;
    }
    if (nargs != code->co_argcount) {
        return 0;
    }

    /* 1. Affine range sum / range_sum_0 / Euclidean floor sum */
    ZaAffinePlan plan;
    int is_range_sum_0 = 0;
    if (match_fast_affine_range(code, insts, cnt, &plan, &is_range_sum_0)) {
        /* All parameters must currently be exact int (not bool/subclass) */
        for (int a = 0; a < nargs; a++) {
            if (args[a] == NULL || Py_TYPE(args[a]) != &PyLong_Type) {
                return 0;
            }
        }
        /* Verify canonical builtins.range and absence of globals["range"] */
        if (!f_globals || !PyDict_CheckExact(f_globals) ||
            !f_builtins || !PyDict_CheckExact(f_builtins)) {
            return 0;
        }
        if (PyDict_GetItemString(f_globals, "range") != NULL) {
            return 0;
        }
        if (PyDict_GetItemString(f_builtins, "range") != (PyObject *)&PyRange_Type) {
            return 0;
        }
        /* For floor sum, make sure _epona_core affine evaluator is available */
        if (plan.has_divisor && ensure_core_affine_plan_fn() == NULL) {
            return 0;
        }

        PyObject *key_range = PyUnicode_InternFromString("range");
        if (!key_range) { PyErr_Clear(); return 0; }
        PyObject *wk = PyTuple_Pack(1, key_range);
        Py_DECREF(key_range);
        if (!wk) { PyErr_Clear(); return 0; }

        PyObject *arg_types = PyTuple_New(nargs);
        if (!arg_types) { Py_DECREF(wk); PyErr_Clear(); return 0; }
        for (int a = 0; a < nargs; a++) {
            PyTuple_SET_ITEM(arg_types, a, Py_NewRef((PyObject *)&PyLong_Type));
        }

        DictEpoch *ge = NULL;
        DictEpoch *be = NULL;
        uint8_t mask = register_guards(f_globals, f_builtins, wk, 1, Py_None, &ge, &be);
        Py_DECREF(wk);

        PyObject *cap = NULL;
        ZaAffinePlan *owned = NULL;
        if (!is_range_sum_0) {
            owned = (ZaAffinePlan *)malloc(sizeof(ZaAffinePlan));
            if (!owned) { Py_DECREF(arg_types); return 0; }
            *owned = plan;
            cap = PyCapsule_New(owned, "epona.owned_ctx", release_owned_ctx_capsule);
            if (!cap) {
                free(owned);
                Py_DECREF(arg_types);
                if (PyErr_Occurred()) PyErr_Clear();
                return 0;
            }
        }

        if (!meta->spec) {
            meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
            if (!meta->spec) { Py_XDECREF(cap); Py_DECREF(arg_types); return 0; }
        }
        uint8_t zero_ek[8] = {0};
        PicEntry *ent = find_or_alloc_pic_slot(meta->spec, nargs, arg_types, zero_ek, 0);
        if (!ent) {
            Py_XDECREF(cap);
            Py_DECREF(arg_types);
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }

        memset(ent, 0, sizeof(*ent));
        if (is_range_sum_0) {
            ent->native_fn = za_fast_range_sum_0_c;
        } else {
            ent->ctx_fn = za_fast_affine_plan_c;
            ent->ctx_ptr = owned;
            ent->library = cap;
        }
        ent->nargs = (uint8_t)nargs;
        ent->check_arg_types = 1;
        for (int a = 0; a < nargs; a++) {
            ent->guard_types[a] = Py_NewRef((PyObject *)&PyLong_Type);
        }
        Py_DECREF(arg_types);

        bind_spec_epochs(meta->spec, mask, f_globals, f_builtins, ge, be);
        meta->state = STATE_SPECIALIZED;
        g_total_fast_kernel_matches++;
        return 1;
    }

    /* 2. Builtin `return sum(xs)` for homogeneous list/tuple of exact int */
    if (nargs == 1 && match_fast_builtin_sum(code, insts, cnt)) {
        PyObject *seq = args[0];
        if (!seq) return 0;
        PyTypeObject *stp = Py_TYPE(seq);
        if (stp != &PyList_Type && stp != &PyTuple_Type) return 0;
        Py_ssize_t len = (stp == &PyList_Type) ? PyList_GET_SIZE(seq) : PyTuple_GET_SIZE(seq);
        if (len == 0) return 0;
        PyObject *e0 = (stp == &PyList_Type) ? PyList_GET_ITEM(seq, 0) : PyTuple_GET_ITEM(seq, 0);
        if (Py_TYPE(e0) != &PyLong_Type) return 0;

        PyObject *canon_sum = ensure_builtin_sum_ref();
        if (!canon_sum || !f_globals || !PyDict_CheckExact(f_globals) ||
            !f_builtins || !PyDict_CheckExact(f_builtins)) {
            return 0;
        }
        if (PyDict_GetItemString(f_globals, "sum") != NULL) return 0;
        if (PyDict_GetItemString(f_builtins, "sum") != canon_sum) return 0;

        PyObject *key_sum = PyUnicode_InternFromString("sum");
        if (!key_sum) { PyErr_Clear(); return 0; }
        PyObject *wk = PyTuple_Pack(1, key_sum);
        Py_DECREF(key_sum);
        if (!wk) { PyErr_Clear(); return 0; }
        PyObject *arg_types = PyTuple_Pack(1, (PyObject *)stp);
        if (!arg_types) { Py_DECREF(wk); PyErr_Clear(); return 0; }

        DictEpoch *ge = NULL;
        DictEpoch *be = NULL;
        uint8_t mask = register_guards(f_globals, f_builtins, wk, 1, Py_None, &ge, &be);
        Py_DECREF(wk);

        if (!meta->spec) {
            meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
            if (!meta->spec) { Py_DECREF(arg_types); return 0; }
        }
        uint8_t ek[8] = {ELEM_KIND_INT, 0, 0, 0, 0, 0, 0, 0};
        PicEntry *ent = find_or_alloc_pic_slot(meta->spec, 1, arg_types, ek, 1);
        Py_DECREF(arg_types);
        if (!ent) {
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }
        memset(ent, 0, sizeof(*ent));
        ent->ctx_fn = za_fast_sum_seq_i64;
        ent->ctx_ptr = NULL;
        ent->nargs = 1;
        ent->check_arg_types = 1;
        ent->check_elem_kinds = 1;
        ent->elem_kinds[0] = ELEM_KIND_INT;
        ent->guard_types[0] = Py_NewRef((PyObject *)stp);

        bind_spec_epochs(meta->spec, mask, f_globals, f_builtins, ge, be);
        meta->state = STATE_SPECIALIZED;
        g_total_fast_kernel_matches++;
        return 1;
    }

    /* 3. Sequence sum loop: `s = init; for x in xs: s += x; return s` */
    int64_t init_i64 = 0;
    double init_f64 = 0.0;
    int loop_kind = (nargs == 1) ? match_fast_sum_loop(code, insts, cnt, &init_i64, &init_f64) : 0;
    if (loop_kind != 0) {
        PyObject *seq = args[0];
        if (!seq) return 0;
        PyTypeObject *stp = Py_TYPE(seq);
        if (stp != &PyList_Type && stp != &PyTuple_Type) return 0;
        Py_ssize_t len = (stp == &PyList_Type) ? PyList_GET_SIZE(seq) : PyTuple_GET_SIZE(seq);
        if (len == 0) return 0;
        PyObject *e0 = (stp == &PyList_Type) ? PyList_GET_ITEM(seq, 0) : PyTuple_GET_ITEM(seq, 0);
        PyTypeObject *etp = Py_TYPE(e0);

        int use_i64 = 0;
        int use_f64 = 0;
        double f64_seed = init_f64;
        if (loop_kind == 1 && etp == &PyLong_Type) {
            use_i64 = 1;
        } else if (loop_kind == 2 && etp == &PyFloat_Type) {
            use_f64 = 1;
        } else if (loop_kind == 1 && etp == &PyFloat_Type &&
                   init_i64 >= -(1LL << 53) && init_i64 <= (1LL << 53)) {
            use_f64 = 1;
            f64_seed = (double)init_i64;
        } else {
            return 0;
        }

        PyObject *cap = NULL;
        const void *ctx_ptr = NULL;
        if (use_i64) {
            if (init_i64 != 0) {
                int64_t *box = (int64_t *)malloc(sizeof(int64_t));
                if (!box) return 0;
                *box = init_i64;
                cap = PyCapsule_New(box, "epona.owned_ctx", release_owned_ctx_capsule);
                if (!cap) { free(box); PyErr_Clear(); return 0; }
                ctx_ptr = box;
            }
        } else {
            double *box = (double *)malloc(sizeof(double));
            if (!box) return 0;
            *box = f64_seed;
            cap = PyCapsule_New(box, "epona.owned_ctx", release_owned_ctx_capsule);
            if (!cap) { free(box); PyErr_Clear(); return 0; }
            ctx_ptr = box;
        }

        PyObject *arg_types = PyTuple_Pack(1, (PyObject *)stp);
        if (!arg_types) { Py_XDECREF(cap); PyErr_Clear(); return 0; }
        if (!meta->spec) {
            meta->spec = (SpecState *)calloc(1, sizeof(SpecState));
            if (!meta->spec) { Py_XDECREF(cap); Py_DECREF(arg_types); return 0; }
        }
        uint8_t ek_val = use_i64 ? ELEM_KIND_INT : ELEM_KIND_FLOAT;
        uint8_t ek[8] = {ek_val, 0, 0, 0, 0, 0, 0, 0};
        PicEntry *ent = find_or_alloc_pic_slot(meta->spec, 1, arg_types, ek, 1);
        Py_DECREF(arg_types);
        if (!ent) {
            Py_XDECREF(cap);
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }

        memset(ent, 0, sizeof(*ent));
        ent->ctx_fn = use_i64 ? za_fast_sum_seq_i64 : za_fast_sum_seq_f64;
        ent->ctx_ptr = ctx_ptr;
        ent->library = cap;
        ent->nargs = 1;
        ent->check_arg_types = 1;
        ent->check_elem_kinds = 1;
        ent->elem_kinds[0] = ek_val;
        ent->guard_types[0] = Py_NewRef((PyObject *)stp);

        meta->state = STATE_SPECIALIZED;
        g_total_fast_kernel_matches++;
        return 1;
    }

    return 0;
}

#endif /* EPONA_FAST_KERNEL_MATCH_H */
