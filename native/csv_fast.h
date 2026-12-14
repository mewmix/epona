#ifndef EPONA_CSV_FAST_H
#define EPONA_CSV_FAST_H

#if EPONA_PY_312

typedef struct {
    int active;
    PyFunctionObject *next_fn;      /* Strong ref to csv.DictReader.__next__ */
    PyObject *expected_code;        /* Borrowed from next_fn->func_code */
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
    g_csv_ctx.expected_code = NULL;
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
                       !reader || !Py_TYPE(reader)->tp_iternext ||
                       !restkey || !restval)) {
        g_csv_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    iternextfunc reader_next = Py_TYPE(reader)->tp_iternext;
    Py_INCREF(reader);
    Py_INCREF(fieldnames);
    Py_INCREF(restkey);
    Py_INCREF(restval);

    PyObject *row = reader_next(reader);
    if (EPONA_UNLIKELY(row == NULL)) {
        Py_DECREF(reader);
        Py_DECREF(fieldnames);
        Py_DECREF(restkey);
        Py_DECREF(restval);
        if (!PyErr_Occurred()) {
            PyErr_SetNone(PyExc_StopIteration);
        }
        return NULL;
    }

    /* Update self.line_num = self.reader.line_num (also after skipping blanks,
     * matching self.fieldnames property side effect in stock DictReader.__next__). */
    while (PyList_CheckExact(row) && PyList_GET_SIZE(row) == 0) {
        Py_DECREF(row);
        row = reader_next(reader);
        if (EPONA_UNLIKELY(row == NULL)) {
            PyObject *ln = PyObject_GetAttr(reader, g_csv_ctx.s_line_num);
            if (ln) {
                PyObject_SetAttr(self, g_csv_ctx.s_line_num, ln);
                Py_DECREF(ln);
            } else {
                PyErr_Clear();
            }
            Py_DECREF(reader);
            Py_DECREF(fieldnames);
            Py_DECREF(restkey);
            Py_DECREF(restval);
            if (!PyErr_Occurred()) {
                PyErr_SetNone(PyExc_StopIteration);
            }
            return NULL;
        }
    }

    PyObject *new_ln = PyObject_GetAttr(reader, g_csv_ctx.s_line_num);
    Py_DECREF(reader);
    if (EPONA_UNLIKELY(!new_ln)) {
        Py_DECREF(row);
        Py_DECREF(fieldnames);
        Py_DECREF(restkey);
        Py_DECREF(restval);
        return NULL;
    }

    /* Store updated line_num directly back into PyDictValues if still shared. */
    PyDictOrValues dov2 = *_PyObject_DictOrValuesPointer(self);
    if (EPONA_LIKELY(_PyDictOrValues_IsValues(dov2) &&
                     ((PyHeapTypeObject *)tp)->ht_cached_keys == g_csv_ctx.shared_keys)) {
        PyDictValues *v2 = _PyDictOrValues_GetValues(dov2);
        PyObject *old_ln = v2->values[g_csv_ctx.idx_line_num];
        v2->values[g_csv_ctx.idx_line_num] = new_ln; /* Steals ref */
        Py_XDECREF(old_ln);
    } else {
        int rc = PyObject_SetAttr(self, g_csv_ctx.s_line_num, new_ln);
        Py_DECREF(new_ln);
        if (rc < 0) {
            Py_DECREF(row);
            Py_DECREF(fieldnames);
            Py_DECREF(restkey);
            Py_DECREF(restval);
            return NULL;
        }
    }

    if (EPONA_UNLIKELY(!PyList_CheckExact(row))) {
        PyObject *as_list = PySequence_List(row);
        Py_DECREF(row);
        if (!as_list) {
            Py_DECREF(fieldnames);
            Py_DECREF(restkey);
            Py_DECREF(restval);
            return NULL;
        }
        row = as_list;
    }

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
}

static PyObject *py_install_csv_dictreader(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *dr_cls = NULL;
    PyObject *next_obj = NULL;
    PyObject *builtins_dict = NULL;
    if (!PyArg_ParseTuple(args, "OOO", &dr_cls, &next_obj, &builtins_dict)) return NULL;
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
    g_csv_ctx.expected_code = fn->func_code;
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
