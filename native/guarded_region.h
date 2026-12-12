#ifndef EPONA_GUARDED_REGION_H
#define EPONA_GUARDED_REGION_H

#if EPONA_PY_312
/* Like GuardedLookup, this is a guard on an existing context kernel. Never
 * retain an application function, closure or its inputs via the code cache. */
typedef struct {
    ZaCtxKernel kernel;
    ZaCtxKernel vm;
    PyObject *capsule;
    PyObject *guards;
    PyObject *keys;
    PyObject *skip_key;  /* Borrowed from keys. */
    PyObject *layout;
    PyTypeObject *record_type;
    int record_cell;
    int data_cell;
} GuardedRegion;

#define EPONA_MIN_RECORD_ROWS 128
#define EPONA_MAX_RECORD_ROWS 262144

/* Copy only demanded numeric fields. The private bytes are a native-endian
 * record stream for the same VM instructions as a packed input. */
static PyObject *project_records(PyObject *rows, PyObject *keys, PyObject *skip_key) {
    int list = PyList_CheckExact(rows);
    Py_ssize_t n = exact_sequence_size(rows), fields = PyTuple_GET_SIZE(keys);
    if (n < EPONA_MIN_RECORD_ROWS || n > EPONA_MAX_RECORD_ROWS) return NULL;
    /* For a proven zero-to-continue edge, sparse inputs can be cheaper
     * interpreted than packing all fields. Stop sampling early on dense
     * inputs. Every admitted row is still checked in the full pass. */
    if (skip_key) {
        int active = 0;
        for (int i = 0; i < 31 && active < 4; ++i) {
            PyObject *row = set_row_at(rows, list, (i * n) / 31);
            PyObject *value = NULL;
            if (!read_lookup_dict(row, skip_key, &value) || !value ||
                !PyLong_CheckExact(value) || !_PyLong_IsCompact((PyLongObject *)value)) return NULL;
            active += _PyLong_CompactValue((PyLongObject *)value) != 0;
        }
        if (active < 4) return NULL;
    }
    PyObject *stream = PyBytes_FromStringAndSize(NULL, n * fields * (Py_ssize_t)sizeof(int32_t));
    if (!stream) return NULL;
    char *out = PyBytes_AS_STRING(stream);
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *row = set_row_at(rows, list, i);
        /* CPython 3.12 Unicode-key tables contain only exact strings.
         * Never probe a general table, even for a literal key: a colliding
         * user key could invoke equality before the original branch runs. */
        if (!lookup_is_unicode_dict(row)) goto fail;
        PyDictObject *dict = (PyDictObject *)row;
        PyDictKeysObject *table = dict->ma_keys;
        PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(table);
        for (Py_ssize_t j = 0; j < fields; ++j) {
            PyObject *key = PyTuple_GET_ITEM(keys, j);
            PyObject *value = NULL;
            if (dict->ma_values == NULL && j < table->dk_nentries && entries[j].me_key == key) {
                value = entries[j].me_value;
            } else if (!read_lookup_dict(row, key, &value)) goto fail;
            if (!value || !PyLong_CheckExact(value) || !_PyLong_IsCompact((PyLongObject *)value)) goto fail;
            int32_t v = (int32_t)_PyLong_CompactValue((PyLongObject *)value);
            memcpy(out, &v, sizeof(v));
            out += sizeof(v);
        }
    }
    return stream;
fail:
    Py_DECREF(stream);
    return NULL;
}

static PyObject *run_guarded_region(const void *context, PyObject *const *args,
                                    Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    const GuardedRegion *plan = context;
    PyThreadState *ts = PyThreadState_Get();
    struct _gc_runtime_state *gc = &ts->interp->gc;
    struct gc_generation *young = &gc->generations[0];
    if ((gc->callbacks && PyList_GET_SIZE(gc->callbacks)) ||
        (gc->enabled && young->threshold && young->count >= young->threshold - 32))
        goto miss;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(plan->guards); i += 2) {
        PyObject *fn = PyWeakref_GET_OBJECT(PyTuple_GET_ITEM(plan->guards, i));
        PyObject *code = PyWeakref_GET_OBJECT(PyTuple_GET_ITEM(plan->guards, i + 1));
        if (!PyFunction_Check(fn) || PyFunction_GET_CODE(fn) != code ||
            epona_monitoring_active(ts, (PyCodeObject *)code)) goto miss;
    }
    if (plan->keys) {
        if (nargs != 1) goto miss;
        PyObject *stream = project_records(args[0], plan->keys, plan->skip_key);
        if (!stream) {
            PyErr_Clear();
            goto miss;
        }
        PyObject *result = plan->vm.fn(plan->vm.ctx, &stream, 1, globals, guard_failed);
        Py_DECREF(stream);
        return result;
    }
    if (plan->layout) {
        PyObject *owner = PyWeakref_GET_OBJECT(PyTuple_GET_ITEM(plan->guards, 0));
        PyObject *cells = PyFunction_GET_CLOSURE(owner);
        if (!cells || plan->record_cell >= PyTuple_GET_SIZE(cells)) goto miss;
        PyObject *record = PyCell_GET(PyTuple_GET_ITEM(cells, plan->record_cell));
        if (!record || Py_TYPE(record) != plan->record_type) goto miss;
        /* The immutable built-in type has a C getset descriptor. Calling
         * Struct.__init__ again can change the layout without rebinding. */
        PyObject *format = PyObject_GetAttrString(record, "format");
        int same = format && PyUnicode_CheckExact(format) &&
                   PyUnicode_Compare(format, plan->layout) == 0;
        Py_XDECREF(format);
        if (!same) {
            PyErr_Clear();
            goto miss;
        }
        if (plan->data_cell >= 0) {
            if (nargs < 0 || nargs >= 8 || plan->data_cell >= PyTuple_GET_SIZE(cells)) goto miss;
            PyObject *data = PyCell_GET(PyTuple_GET_ITEM(cells, plan->data_cell));
            if (!data || !PyBytes_CheckExact(data)) goto miss;
            PyObject *inputs[8];
            for (Py_ssize_t i = 0; i < nargs; ++i) inputs[i] = args[i];
            inputs[nargs] = data;
            return plan->vm.fn(plan->vm.ctx, inputs, nargs + 1, globals, guard_failed);
        }
    }
    return plan->vm.fn(plan->vm.ctx, args, nargs, globals, guard_failed);
miss:
    *guard_failed = 1;
    return NULL;
}

static void free_guarded_region(PyObject *capsule) {
    GuardedRegion *plan = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!plan) return;
    Py_DECREF(plan->capsule);
    Py_DECREF(plan->guards);
    Py_XDECREF(plan->keys);
    Py_XDECREF(plan->layout);
    Py_XDECREF(plan->record_type);
    PyMem_Free(plan);
}

static PyObject *py_guarded_region_kernel(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *vm, *guards, *keys;
    PyObject *layout = NULL;
    PyTypeObject *record_type = NULL;
    int record_cell = -1, data_cell = -1, skip = -1;
    if (!PyArg_ParseTuple(args, "OO!O!i|O!Uii", &vm, &PyTuple_Type, &guards, &PyTuple_Type, &keys, &skip,
                          &PyType_Type, &record_type, &layout, &record_cell, &data_cell)) return NULL;
    if (!PyTuple_CheckExact(keys) || PyTuple_GET_SIZE(keys) > 8 || skip >= PyTuple_GET_SIZE(keys) ||
        (layout && PyTuple_GET_SIZE(keys))) Py_RETURN_NONE;
    for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(keys); ++j)
        if (!PyUnicode_CheckExact(PyTuple_GET_ITEM(keys, j))) Py_RETURN_NONE;
    if (record_type && (!layout || !PyUnicode_CheckExact(layout) || record_cell < 0 ||
                        !(record_type->tp_flags & Py_TPFLAGS_IMMUTABLETYPE))) Py_RETURN_NONE;
    ZaCtxKernel *kernel = PyCapsule_GetPointer(vm, "epona.ctx_native_fn");
    if (!kernel) return NULL;
    Py_ssize_t count = PyTuple_GET_SIZE(guards);
    if (count < 2 || count > 10 || count % 2) Py_RETURN_NONE;
    for (Py_ssize_t i = 0; i < count; i++)
        if (!PyWeakref_CheckRef(PyTuple_GET_ITEM(guards, i))) Py_RETURN_NONE;
    GuardedRegion *plan = PyMem_Calloc(1, sizeof(*plan));
    if (!plan) return PyErr_NoMemory();
    plan->kernel = (ZaCtxKernel){run_guarded_region, plan};
    plan->vm = *kernel;
    PyObject *result = PyCapsule_New(plan, "epona.ctx_native_fn", free_guarded_region);
    if (!result) {
        PyMem_Free(plan);
        return NULL;
    }
    plan->capsule = Py_NewRef(vm);
    plan->guards = Py_NewRef(guards);
    plan->keys = PyTuple_GET_SIZE(keys) ? Py_NewRef(keys) : NULL;
    plan->skip_key = skip >= 0 ? PyTuple_GET_ITEM(keys, skip) : NULL;
    plan->layout = Py_XNewRef(layout);
    plan->record_type = (PyTypeObject *)Py_XNewRef(record_type);
    plan->record_cell = record_cell;
    plan->data_cell = data_cell;
    return result;
}
#endif
#endif
