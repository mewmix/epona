#ifndef EPONA_CSV_FAST_H
#define EPONA_CSV_FAST_H

#if EPONA_PY_312

typedef struct {
    int active;
    PyFunctionObject *next_fn;      /* Strong ref to csv.DictReader.__next__ */
    PyObject *expected_code;
    PyObject *reader_type;
    PyObject *finish_row;
    PyObject *csv_globals;          /* Strong ref to csv.__dict__ */
    PyObject *csv_builtins;         /* Strong ref to builtins.__dict__ */
    PyTypeObject *dr_type;          /* Strong ref to csv.DictReader */
    unsigned int dr_tp_version;
    const PyDictKeysObject *shared_keys;
    Py_ssize_t idx_fieldnames;
    Py_ssize_t idx_restkey;
    Py_ssize_t idx_restval;
    Py_ssize_t idx_reader;
    Py_ssize_t idx_line_num;
    PyObject *s_fieldnames;
    PyObject *s_restkey;
    PyObject *s_restval;
    PyObject *s_reader;
    PyObject *s_line_num;
    vectorcallfunc orig_vc;
    uint64_t csv_globals_ver;
    uint64_t csv_builtins_ver;
    uint64_t hits;
    uint64_t fallbacks;
} CsvFastCtx;

static CsvFastCtx g_csv_ctx = {0};

static void csv_uninstall_internal(void) {
    if (g_csv_ctx.next_fn != NULL) {
        if (g_csv_ctx.next_fn->vectorcall != g_csv_ctx.orig_vc && g_csv_ctx.orig_vc != NULL) {
            g_csv_ctx.next_fn->func_version = 0;
            PyFunction_SetVectorcall(g_csv_ctx.next_fn, g_csv_ctx.orig_vc);
        }
    }
    g_csv_ctx.active = 0;
    Py_CLEAR(g_csv_ctx.next_fn);
    Py_CLEAR(g_csv_ctx.csv_globals);
    Py_CLEAR(g_csv_ctx.csv_builtins);
    Py_CLEAR(g_csv_ctx.dr_type);
    Py_CLEAR(g_csv_ctx.s_fieldnames);
    Py_CLEAR(g_csv_ctx.s_restkey);
    Py_CLEAR(g_csv_ctx.s_restval);
    Py_CLEAR(g_csv_ctx.s_reader);
    Py_CLEAR(g_csv_ctx.s_line_num);
    Py_CLEAR(g_csv_ctx.expected_code);
    Py_CLEAR(g_csv_ctx.reader_type);
    Py_CLEAR(g_csv_ctx.finish_row);
    g_csv_ctx.shared_keys = NULL;
    g_csv_ctx.orig_vc = NULL;
}

static inline int csv_refresh_shared_indices(PyTypeObject *tp) {
    if (!lookup_has_shared_values(tp)) return 0;
    PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
    if (!keys || !DK_IS_UNICODE(keys)) return 0;
    Py_ssize_t idx_fn = -1, idx_rk = -1, idx_rv = -1, idx_rd = -1, idx_ln = -1;
    PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(keys);
    for (Py_ssize_t i = 0; i < keys->dk_nentries; i++) {
        PyObject *k = entries[i].me_key;
        if (!k) continue;
        if (PyUnicode_Compare(k, g_csv_ctx.s_fieldnames) == 0) idx_fn = i;
        else if (PyUnicode_Compare(k, g_csv_ctx.s_restkey) == 0) idx_rk = i;
        else if (PyUnicode_Compare(k, g_csv_ctx.s_restval) == 0) idx_rv = i;
        else if (PyUnicode_Compare(k, g_csv_ctx.s_reader) == 0) idx_rd = i;
        else if (PyUnicode_Compare(k, g_csv_ctx.s_line_num) == 0) idx_ln = i;
    }
    if (idx_fn < 0 || idx_rk < 0 || idx_rv < 0 || idx_rd < 0 || idx_ln < 0) return 0;
    g_csv_ctx.shared_keys = keys;
    g_csv_ctx.idx_fieldnames = idx_fn;
    g_csv_ctx.idx_restkey = idx_rk;
    g_csv_ctx.idx_restval = idx_rv;
    g_csv_ctx.idx_reader = idx_rd;
    g_csv_ctx.idx_line_num = idx_ln;
    return 1;
}

static PyObject *csv_dr_next_vectorcall(
    PyObject *func_obj,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
) {
    PyFunctionObject *func = (PyFunctionObject *)func_obj;
    vectorcallfunc orig_vc = g_csv_ctx.orig_vc ? g_csv_ctx.orig_vc : g_default_func_vectorcall;
    if (EPONA_UNLIKELY(!g_hook_enabled || !g_csv_ctx.active ||
                       kwnames != NULL || PyVectorcall_NARGS(nargsf) != 1 ||
                       func != g_csv_ctx.next_fn ||
                       func->func_code != g_csv_ctx.expected_code ||
                       func->func_globals != g_csv_ctx.csv_globals ||
                       lookup_namespace_version(g_csv_ctx.csv_globals) != g_csv_ctx.csv_globals_ver ||
                       lookup_namespace_version(g_csv_ctx.csv_builtins) != g_csv_ctx.csv_builtins_ver)) {
        if (g_csv_ctx.active) g_csv_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    PyObject *self = args[0];
    PyTypeObject *tp = Py_TYPE(self);
    if (EPONA_UNLIKELY(tp != g_csv_ctx.dr_type || tp->tp_version_tag != g_csv_ctx.dr_tp_version)) {
        g_csv_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    PyDictOrValues dov = *_PyObject_DictOrValuesPointer(self);
    if (EPONA_UNLIKELY(!_PyDictOrValues_IsValues(dov))) {
        g_csv_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }
    PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
    if (EPONA_UNLIKELY(keys != g_csv_ctx.shared_keys)) {
        if (!csv_refresh_shared_indices(tp)) {
            g_csv_ctx.fallbacks++;
            return orig_vc(func_obj, args, nargsf, kwnames);
        }
    }

    PyDictValues *vals = _PyDictOrValues_GetValues(dov);
    PyObject *line_num = vals->values[g_csv_ctx.idx_line_num];
    PyObject *fieldnames = vals->values[g_csv_ctx.idx_fieldnames];
    PyObject *reader = vals->values[g_csv_ctx.idx_reader];
    PyObject *restkey = vals->values[g_csv_ctx.idx_restkey];
    PyObject *restval = vals->values[g_csv_ctx.idx_restval];

    /* Fall back on row 0 (line_num == 0) so self.fieldnames initializes lazily,
     * or if fieldnames is not an exact list / reader has no C tp_iternext. */
    if (EPONA_UNLIKELY(!line_num || !PyLong_CheckExact(line_num) ||
                       !_PyLong_IsCompact((PyLongObject *)line_num) ||
                       _PyLong_CompactValue((PyLongObject *)line_num) == 0 ||
                       !fieldnames || !PyList_CheckExact(fieldnames) ||
                       !reader || (PyObject *)Py_TYPE(reader) != g_csv_ctx.reader_type ||
                       !restkey || !restval)) {
        g_csv_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    /* The input iterator can mutate self, materialize the dict, raise,
     * or even uninstall Epona. Keep the continuation alive across the read.
     * From this point onward restarting __next__ is forbidden. */
    PyObject *finish = Py_NewRef(g_csv_ctx.finish_row);
    int skipped_blank = 0;
    PyObject *row;
    Py_INCREF(reader);
read_row:
    row = Py_TYPE(reader)->tp_iternext(reader);
    if (!row) {
        Py_DECREF(reader);
        Py_DECREF(finish);
        if (!PyErr_Occurred()) PyErr_SetNone(PyExc_StopIteration);
        return NULL;
    }
    if (!g_csv_ctx.active || Py_TYPE(self) != tp || tp != g_csv_ctx.dr_type ||
        tp->tp_version_tag != g_csv_ctx.dr_tp_version ||
        !PyList_CheckExact(row) ||
        ((PyHeapTypeObject *)tp)->ht_cached_keys != g_csv_ctx.shared_keys)
        goto resume;
    dov = *_PyObject_DictOrValuesPointer(self);
    if (!_PyDictOrValues_IsValues(dov)) goto resume;
    vals = _PyDictOrValues_GetValues(dov);
    fieldnames = vals->values[g_csv_ctx.idx_fieldnames];
    restkey = vals->values[g_csv_ctx.idx_restkey];
    restval = vals->values[g_csv_ctx.idx_restval];
    line_num = vals->values[g_csv_ctx.idx_line_num];
    if (!line_num || !PyLong_CheckExact(line_num) ||
        !fieldnames || !PyList_CheckExact(fieldnames) ||
        !restkey || !restval || vals->values[g_csv_ctx.idx_reader] != reader)
        goto resume;
    /* Avoid callbacks while using list storage directly. */
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(fieldnames); i++)
        if (!PyUnicode_CheckExact(PyList_GET_ITEM(fieldnames, i))) goto resume;
    if (skipped_blank && !PyList_GET_SIZE(row)) {
        Py_DECREF(row);
        goto read_row;
    }
    PyObject *new_ln = PyObject_GetAttr(reader, g_csv_ctx.s_line_num);
    if (!new_ln) {
        Py_DECREF(reader);
        Py_DECREF(finish);
        Py_DECREF(row);
        return NULL;
    }
    vals->values[g_csv_ctx.idx_line_num] = new_ln;
    Py_DECREF(line_num);
    if (!PyList_GET_SIZE(row)) {
        skipped_blank = 1;
        Py_DECREF(row);
        goto read_row;
    }
    Py_DECREF(reader);
    Py_DECREF(finish);
    Py_INCREF(fieldnames);
    Py_INCREF(restkey);
    Py_INCREF(restval);

    Py_ssize_t lf = PyList_GET_SIZE(fieldnames);
    Py_ssize_t lr = PyList_GET_SIZE(row);
    Py_ssize_t m = lf < lr ? lf : lr;
    Py_ssize_t out_sz = lf < lr ? lf + 1 : lf;

    PyObject *out = _PyDict_NewPresized(out_sz);
    if (EPONA_UNLIKELY(!out)) {
        Py_DECREF(row);
        Py_DECREF(fieldnames);
        Py_DECREF(restkey);
        Py_DECREF(restval);
        return NULL;
    }

    PyObject **fn_items = ((PyListObject *)fieldnames)->ob_item;
    PyObject **row_items = ((PyListObject *)row)->ob_item;
    for (Py_ssize_t i = 0; i < m; i++) {
        PyObject *k = fn_items[i];
        PyObject *v = row_items[i];
        int rc;
        if (EPONA_LIKELY(PyUnicode_CheckExact(k))) {
            Py_hash_t h = ((PyASCIIObject *)k)->hash;
            if (EPONA_UNLIKELY(h == -1)) {
                h = PyObject_Hash(k);
                if (h == -1) {
                    Py_DECREF(out);
                    Py_DECREF(row);
                    Py_DECREF(fieldnames);
                    Py_DECREF(restkey);
                    Py_DECREF(restval);
                    return NULL;
                }
            }
            rc = _PyDict_SetItem_KnownHash(out, k, v, h);
        } else {
            rc = PyDict_SetItem(out, k, v);
        }
        if (EPONA_UNLIKELY(rc < 0)) {
            Py_DECREF(out);
            Py_DECREF(row);
            Py_DECREF(fieldnames);
            Py_DECREF(restkey);
            Py_DECREF(restval);
            return NULL;
        }
    }

    if (EPONA_UNLIKELY(lf < lr)) {
        PyObject *extra = PyList_GetSlice(row, lf, lr);
        if (!extra || PyDict_SetItem(out, restkey, extra) < 0) {
            Py_XDECREF(extra);
            Py_DECREF(out);
            Py_DECREF(row);
            Py_DECREF(fieldnames);
            Py_DECREF(restkey);
            Py_DECREF(restval);
            return NULL;
        }
        Py_DECREF(extra);
    } else if (EPONA_UNLIKELY(lf > lr)) {
        for (Py_ssize_t i = lr; i < lf; i++) {
            if (PyDict_SetItem(out, fn_items[i], restval) < 0) {
                Py_DECREF(out);
                Py_DECREF(row);
                Py_DECREF(fieldnames);
                Py_DECREF(restkey);
                Py_DECREF(restval);
                return NULL;
            }
        }
    }

    Py_DECREF(row);
    Py_DECREF(fieldnames);
    Py_DECREF(restkey);
    Py_DECREF(restval);
    g_csv_ctx.hits++;
    return out;

resume:
    Py_DECREF(reader);
    g_csv_ctx.fallbacks++;
    PyObject *result = PyObject_CallFunctionObjArgs(finish, self, row, NULL);
    Py_DECREF(finish);
    Py_DECREF(row);
    return result;
}

static PyObject *py_install_csv_dictreader(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *dr_cls = NULL;
    PyObject *next_obj = NULL;
    PyObject *builtins_dict = NULL;
    PyObject *reader_type, *finish;
    if (!PyArg_ParseTuple(args, "OOOOO", &dr_cls, &next_obj, &builtins_dict,
                          &reader_type, &finish)) return NULL;
    if (!PyType_Check(reader_type) || !((PyTypeObject *)reader_type)->tp_iternext ||
        !PyFunction_Check(finish)) Py_RETURN_FALSE;
    if (!PyType_Check(dr_cls) || !PyFunction_Check(next_obj) || !PyDict_CheckExact(builtins_dict)) {
        Py_RETURN_FALSE;
    }
    PyFunctionObject *fn = (PyFunctionObject *)next_obj;
    PyTypeObject *tp = (PyTypeObject *)dr_cls;
    if (!fn->func_globals || !PyDict_CheckExact(fn->func_globals) || !fn->vectorcall) {
        Py_RETURN_FALSE;
    }
    if (g_csv_ctx.active && g_csv_ctx.next_fn == fn) {
        Py_RETURN_TRUE;
    }
    csv_uninstall_internal();

    g_csv_ctx.s_fieldnames = PyUnicode_InternFromString("_fieldnames");
    g_csv_ctx.s_restkey = PyUnicode_InternFromString("restkey");
    g_csv_ctx.s_restval = PyUnicode_InternFromString("restval");
    g_csv_ctx.s_reader = PyUnicode_InternFromString("reader");
    g_csv_ctx.s_line_num = PyUnicode_InternFromString("line_num");
    if (!g_csv_ctx.s_fieldnames || !g_csv_ctx.s_restkey || !g_csv_ctx.s_restval ||
        !g_csv_ctx.s_reader || !g_csv_ctx.s_line_num) {
        csv_uninstall_internal();
        return NULL;
    }

    /* Force tp_version_tag assignment via a harmless lookup. */
    (void)_PyType_Lookup(tp, g_csv_ctx.s_fieldnames);
    if (!tp->tp_version_tag) {
        csv_uninstall_internal();
        Py_RETURN_FALSE;
    }

    g_csv_ctx.next_fn = (PyFunctionObject *)Py_NewRef(next_obj);
    g_csv_ctx.expected_code = Py_NewRef(fn->func_code);
    g_csv_ctx.reader_type = Py_NewRef(reader_type);
    g_csv_ctx.finish_row = Py_NewRef(finish);
    g_csv_ctx.csv_globals = Py_NewRef(fn->func_globals);
    g_csv_ctx.csv_builtins = Py_NewRef(builtins_dict);
    g_csv_ctx.dr_type = (PyTypeObject *)Py_NewRef(dr_cls);
    g_csv_ctx.dr_tp_version = tp->tp_version_tag;
    g_csv_ctx.shared_keys = NULL;
    g_csv_ctx.orig_vc = fn->vectorcall;
    g_csv_ctx.csv_globals_ver = lookup_namespace_version(fn->func_globals);
    g_csv_ctx.csv_builtins_ver = lookup_namespace_version(builtins_dict);
    g_csv_ctx.hits = 0;
    g_csv_ctx.fallbacks = 0;
    g_csv_ctx.active = 1;

    if (fn->func_code && PyCode_Check(fn->func_code)) {
        ((PyCodeObject *)fn->func_code)->co_version = 0;
    }
    fn->func_version = 0;
    PyFunction_SetVectorcall(fn, csv_dr_next_vectorcall);
    Py_RETURN_TRUE;
}

static PyObject *py_uninstall_csv_dictreader(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    csv_uninstall_internal();
    Py_RETURN_NONE;
}

static PyObject *py_csv_dictreader_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue("(KK)", (unsigned long long)g_csv_ctx.hits,
                         (unsigned long long)g_csv_ctx.fallbacks);
}

#endif /* EPONA_PY_312 */
#endif /* EPONA_CSV_FAST_H */
