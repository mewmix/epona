/* Included in eval_hook.c after the version-specific adapter. */
#if EPONA_PY_312
static int straight_suffix(const _Py_CODEUNIT *units, int i, int end) {
    for (; i < end;) {
        int opcode = _PyOpcode_Deopt[units[i].op.code];
        if (_PyOpcode_Jump[opcode >> 5] & (1u << (opcode & 31))) return 0;
        i += 1 + _PyOpcode_Caches[opcode];
    }
    return i == end;
}

/* Re-derive the only safe PC from the actual code, ignoring specialization
 * counters and skipping inline caches. Never trust a caller-supplied offset. */
static int prefix_shape(PyCodeObject *code, const EponaPrefix *plan) {
    if (!g_partial_execution || Py_SIZE(code) < 32 || Py_SIZE(code) > 2048 ||
        code->co_argcount < 1 || code->co_argcount > 8 || code->co_kwonlyargcount ||
        code->co_ncellvars || code->co_nfreevars || PyBytes_GET_SIZE(code->co_exceptiontable) ||
        !PyTuple_GET_SIZE(code->co_names) ||
        (code->co_flags & (CO_OPTIMIZED | CO_NEWLOCALS)) != (CO_OPTIMIZED | CO_NEWLOCALS) ||
        (code->co_flags & (CO_VARARGS | CO_VARKEYWORDS | CO_GENERATOR | CO_COROUTINE |
                           CO_ASYNC_GENERATOR | CO_ITERABLE_COROUTINE))) return 0;
    const _Py_CODEUNIT *units = _PyCode_CODE(code);
    if (units[0].op.code != RESUME) return 0;
    int depth = 0, stores = 0, work = 0, previous = RESUME;
    for (int i = 1; i < Py_SIZE(code);) {
        int op = _PyOpcode_Deopt[units[i].op.code];
        int arg = units[i].op.arg;
        switch (op) {
            case LOAD_FAST:
                if (arg >= code->co_argcount + stores) return 0;
                depth++;
                break;
            case LOAD_CONST:
                if (arg >= PyTuple_GET_SIZE(code->co_consts) ||
                    !PyFloat_CheckExact(PyTuple_GET_ITEM(code->co_consts, arg))) return 0;
                depth++;
                break;
            case BINARY_OP:
                if (depth < 2 || (arg != NB_ADD && arg != NB_SUBTRACT &&
                    arg != NB_MULTIPLY && arg != NB_TRUE_DIVIDE)) return 0;
                work++;
                depth--;
                break;
            case STORE_FAST:
                if (depth != 1 || previous != BINARY_OP || arg != code->co_argcount + stores ||
                    arg >= code->co_nlocals || stores >= EPONA_PREFIX_OUTPUTS) return 0;
                stores++;
                depth = 0;
                break;
            case LOAD_GLOBAL:
                return work >= 32 && stores && !depth && (arg & 1) &&
                    straight_suffix(units, i, (int)Py_SIZE(code)) &&
                    (!plan || (plan->resume_byte == (unsigned int)i * 2 &&
                     plan->inputs == (unsigned int)code->co_argcount &&
                     plan->outputs == (unsigned int)stores));
            default:
                return 0;
        }
        previous = op;
        i += 1 + _PyOpcode_Caches[op];
    }
    return 0;
}

static int prefix_candidate(PyCodeObject *code) {
    return g_partial_execution && prefix_shape(code, NULL);
}

static PyObject *py_prefix_candidate(PyObject *self, PyObject *code) {
    return PyBool_FromLong(PyCode_Check(code) && prefix_candidate((PyCodeObject *)code));
}
#else
static int prefix_candidate(PyCodeObject *code) { (void)code; return 0; }
#endif
