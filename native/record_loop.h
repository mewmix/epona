/* CPython 3.12 storage adapter for bounded complete loops. No Python objects
 * cross into the Zig scalar program. Names and constants are immutable. */
#if EPONA_PY_312
typedef struct { uint64_t bits, integer; } RecordValue;
typedef struct { uint8_t op, dst, lhs, rhs; } RecordOp;
typedef int (*RecordStep)(void *, const void *, size_t);
typedef struct {
    ZaCtxKernel kernel;
    RecordStep step;
    RecordValue initial[32];
    RecordOp program[48];
    LookupField fields[8];
    PyObject *keys, *receiver, *method, *method_code, *method_name;
    const PyDictKeysObject *method_keys;
    Py_ssize_t entries, shadow_index;
    unsigned int version;
    Py_ssize_t width, count, body, length, result;
    int kind; /* 0 instance, 1 exact dict, 2 exact tuple, 3 float stream */
    int none_mask, size_reg, sum_reg, prefix;
    PyObject *builtins, *sum_name, *len_name;
} RecordPlan;

static int record_number(PyObject *value, RecordValue *out) {
    if (!value) return 0;
    if (PyFloat_CheckExact(value)) {
        double n = PyFloat_AS_DOUBLE(value);
        memcpy(&out->bits, &n, sizeof(n));
        out->integer = 0;
    } else if (PyLong_CheckExact(value) && _PyLong_IsCompact((PyLongObject *)value)) {
        out->bits = (uint64_t)_PyLong_CompactValue((PyLongObject *)value);
        out->integer = 1;
    } else if (PyBool_Check(value)) {
        out->bits = value == Py_True;
        out->integer = 1;
    } else return 0;
    return 1;
}

/* A Python function is a non-data descriptor. Prove absence of an instance
 * override even if another row has grown the class's shared keys. */
static int record_unshadowed(PyObject *row, const RecordPlan *plan) {
    PyTypeObject *type = Py_TYPE(row);
    if (!type->tp_dictoffset) return 1;
    if (!lookup_has_shared_values(type)) return 0;
    PyDictOrValues storage = *_PyObject_DictOrValuesPointer(row);
    if (!_PyDictOrValues_IsValues(storage)) {
        PyObject *dict = _PyDictOrValues_GetDict(storage);
        return lookup_is_unicode_dict(dict) && !PyDict_GetItemWithError(dict, plan->method_name) && !PyErr_Occurred();
    }
    PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
    if (!keys || keys != plan->method_keys || keys->dk_nentries != plan->entries) return 0;
    return plan->shadow_index < 0 || !_PyDictOrValues_GetValues(storage)->values[plan->shadow_index];
}

/* Validate the actual callable, even if a binding changed during compilation.
 * Exact Unicode-only tables exclude arbitrary key comparisons. */
static PyObject *record_builtin(PyObject *globals, PyObject *builtins, PyObject *key, const char *name) {
    if (!lookup_is_unicode_dict(globals) || !lookup_is_unicode_dict(builtins) ||
        !lookup_is_unicode_dict(PyImport_GetModuleDict())) return NULL;
    PyObject *fn = lookup_binding(globals, builtins, key);
    if (!fn || Py_TYPE(fn) != &PyCFunction_Type ||
        PyCFunction_GET_SELF(fn) != PyDict_GetItemString(PyImport_GetModuleDict(), "builtins") ||
        strcmp(((PyCFunctionObject *)fn)->m_ml->ml_name, name)) return NULL;
    return fn;
}

/* Only the monomorphic layout survives a call. Additional types are pinned
 * by the exact outer sequence under the GIL, so no class ownership or cache
 * invalidation crosses invocations. Never transfer a method proof. */
typedef struct {
    PyTypeObject *type;
    LookupField fields[8];
} RecordLayout;

static EPONA_COLD const LookupField *record_layout(const RecordPlan *p, RecordLayout *cache,
                                                  int *used, PyTypeObject *type) {
    if (p->method) return NULL;
    for (int i = 0; i < *used; ++i)
        if (cache[i].type == type) return cache[i].fields;
    if (*used == 3 || type->tp_getattro != PyObject_GenericGetAttr || !lookup_safe_mro(type))
        return NULL;
    RecordLayout *layout = &cache[*used];
    memset(layout, 0, sizeof(*layout));
    for (Py_ssize_t j = 0; j < p->count; ++j) {
        if (!plan_lookup_field(&layout->fields[j], type, p->fields[j].name)) return NULL;
    }
    layout->type = type;
    ++*used;
    return layout->fields;
}

static PyObject *run_record_loop(const void *context, PyObject *const *args, Py_ssize_t nargs,
                                 PyObject *globals, int *guard_failed) {
    const RecordPlan *plan = context;
    Py_ssize_t n = nargs == 1 ? exact_sequence_size(args[0]) : -1;
    if (n < EPONA_MIN_RECORD_ROWS || n > EPONA_MAX_RECORD_ROWS) goto miss;
    PyThreadState *ts = PyThreadState_Get();
    struct _gc_runtime_state *gc = &ts->interp->gc;
    if ((gc->callbacks && PyList_GET_SIZE(gc->callbacks)) || !epona_c_stack_has_headroom(ts)) goto miss;
    int list = PyList_CheckExact(args[0]);
    RecordLayout layouts[3];
    int used = 0;
    PyTypeObject *type = NULL;
    if (plan->receiver) {
        PyObject *owner = PyWeakref_GET_OBJECT(plan->receiver);
        if (owner != Py_None && ((PyTypeObject *)owner)->tp_version_tag == plan->version)
            type = (PyTypeObject *)owner;
        else if (plan->method) goto miss;
    }
    if (plan->method) {
        PyObject *method = PyWeakref_GET_OBJECT(plan->method);
        PyObject *code = PyWeakref_GET_OBJECT(plan->method_code);
        if (!PyFunction_Check(method) || PyFunction_GET_CODE(method) != code ||
            ((PyFunctionObject *)method)->vectorcall != g_default_func_vectorcall ||
            epona_monitoring_active(PyThreadState_Get(), (PyCodeObject *)code)) goto miss;
    }
    RecordValue regs[32];
    memcpy(regs, plan->initial, sizeof(regs));
    if (plan->size_reg >= 0) {
        if (!record_builtin(globals, plan->builtins, plan->len_name, "len")) goto miss;
        regs[plan->size_reg] = (RecordValue){(uint64_t)n, 1};
    }
    if (plan->sum_reg >= 0) {
        PyObject *sum = record_builtin(globals, plan->builtins, plan->sum_name, "sum");
        if (!sum || plan->kind != 3) goto miss;
        /* Keep the interpreter's compensated sum. Validate the entire domain
         * before calling it, never replay a custom addition or iterator. */
        for (Py_ssize_t i = 0; i < n; ++i)
            if (!PyFloat_CheckExact(set_row_at(args[0], list, i))) goto miss;
        struct gc_generation *young = &gc->generations[0];
        if (gc->enabled && young->threshold && young->count >= young->threshold - 32) goto miss;
        PyObject *value = PyObject_CallOneArg(sum, args[0]);
        if (!value) return NULL;
        int ok = PyFloat_CheckExact(value) && record_number(value, &regs[plan->sum_reg]);
        Py_DECREF(value);
        if (!ok || exact_sequence_size(args[0]) != n) goto miss;
    }
    if (plan->prefix && !plan->step(regs, plan->program, plan->prefix)) goto miss;
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *row = set_row_at(args[0], list, i);
        const LookupField *fields = plan->fields;
        if (plan->kind == 3) {
            if (!PyFloat_CheckExact(row) || !record_number(row, regs)) goto miss;
        } else if (plan->kind == 1) {
            if (!lookup_is_unicode_dict(row)) goto miss;
        } else if (plan->kind == 2) {
            if (!PyTuple_CheckExact(row) || PyTuple_GET_SIZE(row) != plan->width) goto miss;
        } else if (Py_TYPE(row) != type) {
            fields = record_layout(plan, layouts, &used, Py_TYPE(row));
            if (!fields) goto miss;
        } else if (plan->method && !record_unshadowed(row, plan)) goto miss;
        for (Py_ssize_t j = 0; j < plan->count; ++j) {
            const LookupField *field = &fields[j];
            PyObject *v;
            if (plan->kind == 1) {
                PyDictObject *d = (PyDictObject *)row;
                PyDictUnicodeEntry *items = DK_UNICODE_ENTRIES(d->ma_keys);
                Py_ssize_t k = field->index;
                if (!d->ma_values && k >= 0 && k < d->ma_keys->dk_nentries && items[k].me_key == field->name)
                    v = items[k].me_value;
                else v = PyDict_GetItemWithError(row, field->name);
            }
            else if (plan->kind == 2) v = PyTuple_GET_ITEM(row, j);
            else v = lookup_instance_field(field, row);
            if (plan->none_mask & (1 << j)) {
                if (!v) goto miss;
                regs[j] = (RecordValue){v == Py_None, 1};
            } else if (!record_number(v, &regs[j])) goto miss;
        }
        int status = plan->step(regs, plan->program + plan->prefix, plan->body - plan->prefix);
        if (!status) goto miss;
        if (status == 2) break;
    }
    if (!plan->step(regs, plan->program + plan->body, plan->length - plan->body)) goto miss;
    RecordValue result = regs[plan->result];
    /* An untouched accumulator may be the original constant object. */
    if (result.integer || (!plan->initial[plan->result].integer &&
                           result.bits == plan->initial[plan->result].bits)) goto miss;
    double number;
    memcpy(&number, &result.bits, sizeof(number));
    return PyFloat_FromDouble(number);
miss:
    PyErr_Clear();
    *guard_failed = 1;
    return NULL;
}

static void release_record_plan(RecordPlan *plan) {
    Py_XDECREF(plan->keys);
    Py_XDECREF(plan->builtins);
    Py_XDECREF(plan->len_name);
    Py_XDECREF(plan->sum_name);
    Py_XDECREF(plan->receiver);
    Py_XDECREF(plan->method);
    Py_XDECREF(plan->method_name);
    Py_XDECREF(plan->method_code);
    PyMem_Free(plan);
}

static void free_record_loop(PyObject *capsule) {
    RecordPlan *plan = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (plan) release_record_plan(plan);
}

static PyObject *py_record_method(PyObject *self, PyObject *args) {
    PyObject *row, *name;
    if (!PyArg_ParseTuple(args, "OO", &row, &name)) return NULL;
    PyTypeObject *type = Py_TYPE(row);
    if (!PyUnicode_CheckExact(name) || type->tp_getattro != PyObject_GenericGetAttr ||
        !lookup_safe_mro(type)) Py_RETURN_NONE;
    PyObject *fn = _PyType_Lookup(type, name);
    if (!fn || !PyFunction_Check(fn)) Py_RETURN_NONE;
    return Py_NewRef(fn);
}

static PyObject *py_record_loop(PyObject *self, PyObject *args) {
    PyObject *step, *row, *keys, *initial, *ops, *name, *fn, *code;
    Py_ssize_t body, result;
    int kind, none_mask = 0, size_reg = -1, sum_reg = -1, prefix = 0;
    PyObject *builtins = NULL;
    if (!PyArg_ParseTuple(args, "OOiOOOnnOOO|iiiOi", &step, &row, &kind, &keys, &initial, &ops,
                          &body, &result, &name, &fn, &code, &none_mask, &size_reg, &sum_reg, &builtins, &prefix)) return NULL;
    if (!PyCapsule_IsValid(step, "epona.record_step.v1") || kind < 0 || kind > 3 ||
        (size_reg != -1 && (size_reg < 8 || size_reg >= 32)) ||
        (sum_reg != -1 && (sum_reg < 8 || sum_reg >= 32)) ||
        ((size_reg >= 0 || sum_reg >= 0) && !lookup_is_unicode_dict(builtins)) ||
        !PyTuple_CheckExact(keys) || !PyTuple_CheckExact(initial) || !PyBytes_CheckExact(ops) ||
        PyTuple_GET_SIZE(initial) != 32 || !PyTuple_GET_SIZE(keys) || PyTuple_GET_SIZE(keys) > 8 ||
        PyBytes_GET_SIZE(ops) > 48 * 4 || PyBytes_GET_SIZE(ops) % 4 ||
        prefix < 0 || prefix >= body || body > PyBytes_GET_SIZE(ops)/4 || result < 0 || result >= 32) Py_RETURN_NONE;
    RecordPlan *p = PyMem_Calloc(1, sizeof(*p));
    if (!p) return PyErr_NoMemory();
    p->step = (RecordStep)PyCapsule_GetPointer(step, "epona.record_step.v1");
    p->count = p->width = kind == 3 ? 0 : PyTuple_GET_SIZE(keys);
    p->prefix = prefix;
    p->none_mask = none_mask;
    p->size_reg = size_reg;
    p->sum_reg = sum_reg;
    if (size_reg >= 0 || sum_reg >= 0) {
        p->builtins = Py_NewRef(builtins);
        p->len_name = PyUnicode_InternFromString("len");
        p->sum_name = PyUnicode_InternFromString("sum");
        if (!p->len_name || !p->sum_name) goto fail;
    }
    p->keys = Py_NewRef(keys);
    p->result = result;
    p->kind = kind;
    p->body = body;
    p->length = PyBytes_GET_SIZE(ops)/4;
    memcpy(p->program, PyBytes_AS_STRING(ops), PyBytes_GET_SIZE(ops));
    for (int j = 0; j < 32; ++j)
        if (!record_number(PyTuple_GET_ITEM(initial, j), &p->initial[j])) goto fail;
    for (int j = 0; j < p->length; ++j) {
        RecordOp op = p->program[j];
        if (op.op > 8 || op.lhs >= 32 || op.rhs >= 32) goto fail;
        if (op.op == 4 || op.op == 5) {
            if (j < prefix || op.dst <= j - prefix || op.dst > body - prefix) goto fail;
        } else if (op.op >= 7) {
            if (j < prefix || j >= body) goto fail;
        } else if (op.dst < 8 || op.dst >= 32) goto fail;
    }
    PyTypeObject *type = Py_TYPE(row);
    if (!kind && type->tp_getattro == PyObject_GenericGetAttr && lookup_safe_mro(type)) {
        p->receiver = PyWeakref_NewRef((PyObject *)type, NULL);
        if (!p->receiver) goto fail;
        if (name != Py_None) {
            if (!PyUnicode_CheckExact(name) || !PyFunction_Check(fn) || !PyCode_Check(code) ||
                PyFunction_GET_CODE(fn) != code || _PyType_Lookup(type, name) != fn) goto fail;
            p->method = PyWeakref_NewRef(fn, NULL);
            p->method_code = PyWeakref_NewRef(code, NULL);
            p->method_name = Py_NewRef(name);
            if (!p->method || !p->method_code || _PyType_Lookup(type, name) != fn) goto fail;
            if (lookup_has_shared_values(type)) {
                PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
                if (!keys || !DK_IS_UNICODE(keys)) goto fail;
                p->method_keys = keys;
                p->entries = keys->dk_nentries;
                p->shadow_index = -1;
                PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(keys);
                for (Py_ssize_t j = 0; j < p->entries; ++j) {
                    PyObject *key = entries[j].me_key;
                    if (key && PyUnicode_Compare(key, name) == 0) p->shadow_index = j;
                }
            }
        }
    }
    for (int j = 0; j < p->count; ++j) {
        PyObject *key = PyTuple_GET_ITEM(keys, j);
        if (!PyUnicode_CheckExact(key)) goto fail;
        p->fields[j].name = key;
        if (kind == 1) {
            if (!lookup_is_unicode_dict(row)) goto fail;
            PyDictKeysObject *table = ((PyDictObject *)row)->ma_keys;
            p->fields[j].index = -1;
            for (Py_ssize_t k = 0; k < table->dk_nentries && k < 32; ++k)
                if (DK_UNICODE_ENTRIES(table)[k].me_key == key) p->fields[j].index = k;
        }
        if (p->receiver && !plan_lookup_field(&p->fields[j], type, key))
            Py_CLEAR(p->receiver);
    }
    p->version = type->tp_version_tag;
    if (!p->version || type->tp_getattro != PyObject_GenericGetAttr) Py_CLEAR(p->receiver);
    if (!kind && name != Py_None && !p->receiver) goto fail;
    p->kernel = (ZaCtxKernel){run_record_loop, p};
    PyObject *capsule = PyCapsule_New(p, "epona.ctx_native_fn", free_record_loop);
    if (capsule) return capsule;
fail:
    release_record_plan(p);
    if (PyErr_Occurred()) return NULL;
    Py_RETURN_NONE;
}
#endif
