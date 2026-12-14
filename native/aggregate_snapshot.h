/* Included after set_snapshot.h in the version-specific hook. */
#include "aggregate.h"

static int aggregate_cost(PyObject *rows, PyObject *queries, int op,
                          double *prepare, double *stock) {
    Py_ssize_t n = exact_sequence_size(rows), m = exact_sequence_size(queries);
    if (op < AG_EQ || op > AG_ANTI || n <= 0 || m <= 0 ||
        n > 262144 || m > 262144 - n) return 0;
    /* Nanosecond estimates include dispatch, conversion and boxing. */
    *prepare = 4000.0 + 14.0 * n + 32.0 * m;
    if (op >= AG_GROUP || op == AG_EQ) {
        *prepare += (op == AG_GROUP ? 105.0 : 55.0) * (n + m);
        if (op == AG_SEMI || op == AG_ANTI) {
            // Membership short-circuits. Charge less than a full generator scan.
            *stock = 2.0 * n * m;
            return 1;
        }
    }
    else if (op == AG_VECTOR) *prepare += 25.0 * n + 50.0 * m;
    else if (op == AG_QUADRATIC) *prepare += 4.0 * n + 24.0 * m;
    else if (op <= AG_WINDOW || op >= AG_DISTANCE || op == AG_PIECE) {
        int levels = 0;
        for (Py_ssize_t size = n; size; size >>= 1) levels++;
        *prepare += (op == AG_PIECE ? 16.0 : 6.0) * levels * (n + (op == AG_WINDOW || op == AG_PIECE ? 2 : 1) * m);
    }
    *stock = 12.0 * n * m;
    return 1;
}

static PyObject *py_aggregate_cost(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *rows, *queries;
    double prepare, stock;
    int op;
    if (!PyArg_ParseTuple(args, "OOi", &rows, &queries, &op)) return NULL;
    if (!aggregate_cost(rows, queries, op, &prepare, &stock)) Py_RETURN_NONE;
    return Py_BuildValue("(dd)", prepare, stock);
}

static int aggregate_integer(PyObject *value, int64_t *out) {
    if (!PyLong_CheckExact(value)) return 0;
    int overflow;
    *out = PyLong_AsLongLongAndOverflow(value, &overflow);
    return !overflow && !PyErr_Occurred();
}

/* A field is an optional unpack arity followed by at most two constant
 * selectors. Read only exact storage. A failed proof replays Python. */
static PyObject *aggregate_field(PyObject *item, PyObject *field) {
    for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(field); j++) {
        PyObject *key = PyTuple_GET_ITEM(field, j);
        if (j == 0) {
            int64_t width;
            if (!aggregate_integer(key, &width) || (width && exact_sequence_size(item) != width))
                return NULL;
        } else if (PyLong_CheckExact(key)) {
            int64_t i;
            Py_ssize_t n = exact_sequence_size(item);
            if (n < 0 || !aggregate_integer(key, &i) || i < -n || i >= n) return NULL;
            item = set_row_at(item, PyList_CheckExact(item), (Py_ssize_t)(i < 0 ? n+i : i));
        } else {
            if (!PyUnicode_CheckExact(key) || !PyDict_CheckExact(item)) return NULL;
#if EPONA_PY_312
            PyObject *value;
            if (!read_lookup_dict(item, key, &value)) return NULL;
            item = value;
#else
            if (PyDict_GET_SIZE(item) > 16) return NULL;
            Py_ssize_t pos = 0;
            PyObject *k, *v;
            while (PyDict_Next(item, &pos, &k, &v)) if (!PyUnicode_CheckExact(k)) return NULL;
            item = PyDict_GetItemWithError(item, key);
#endif
            if (!item) return NULL;
        }
    }
    return item;
}

/* Only exact, restartable builtins. Never probe an arbitrary length hint. */
static Py_ssize_t single_size(PyObject *arg) {
    Py_ssize_t n = exact_sequence_size(arg);
    if (n >= 0) return n;
#if EPONA_PY_312
    if (Py_IS_TYPE(arg, &PyDictKeys_Type) || Py_IS_TYPE(arg, &PyDictValues_Type)) {
        PyDictObject *dict = ((_PyDictViewObject *)arg)->dv_dict;
        return dict && PyDict_CheckExact(dict) ? PyDict_GET_SIZE(dict) : -1;
    }
#endif
    if (!PyRange_Check(arg) && !PyMemoryView_Check(arg)) return -1;
    n = PyObject_Length(arg);
    if (n < 0) PyErr_Clear(); /* released view or unrepresentable range */
    return n;
}

static int single_snapshot(PyObject *rows, PyObject *field, PyObject *other,
                           int flags, EponaAggregate *a) {
    Py_ssize_t n = other ? exact_sequence_size(rows) : single_size(rows);
    if (other) {
        Py_ssize_t m = exact_sequence_size(other);
        if (m < n) n = m;
    }
    if (n < (g_experimental_semantics ? 32 : 512) || n > 262144 || !PyTuple_CheckExact(field) ||
        PyTuple_GET_SIZE(field) > 3) return 0;
    a->n = (size_t)n;
    a->m = 1;
    int indexed = flags & AG_PAIRS; /* enumerate supplies the index as weight */
    a->keys = PyMem_Malloc((n * (other || indexed ? 2 : 1) + 1) * sizeof(int64_t));
    if (!a->keys) return 0;
    a->values = a->keys + (other || indexed ? n : 0);
    a->upper = a->queries = a->values + n;
    a->queries[0] = 0; /* The original moment evaluated once at q=0. */
    if (exact_sequence_size(rows) < 0) {
        if (other || indexed || PyTuple_GET_SIZE(field)) return 0;
#if EPONA_PY_312
        if (Py_IS_TYPE(rows, &PyDictKeys_Type) || Py_IS_TYPE(rows, &PyDictValues_Type)) {
            PyObject *dict = (PyObject *)((_PyDictViewObject *)rows)->dv_dict;
            Py_ssize_t pos = 0, j = 0;
            PyObject *key, *value;
            while (PyDict_Next(dict, &pos, &key, &value)) {
                PyObject *item = Py_IS_TYPE(rows, &PyDictKeys_Type) ? key : value;
                if (j >= n || !aggregate_integer(item, &a->values[j++])) return 0;
            }
            return j == n;
        }
#endif
        if (!PyMemoryView_Check(rows) || !PyMemoryView_GET_BASE(rows) ||
            !PyBytes_CheckExact(PyMemoryView_GET_BASE(rows))) return 0;
        Py_buffer *view = PyMemoryView_GET_BUFFER(rows);
        if (!view->readonly || view->ndim != 1 || !view->format ||
            !PyBuffer_IsContiguous(view, 'C')) return 0;
        if (!strcmp(view->format, "q") && view->itemsize == 8) {
            memcpy(a->values, view->buf, (size_t)n * 8);
        } else if (!strcmp(view->format, "B") && view->itemsize == 1) {
            for (Py_ssize_t j = 0; j < n; j++) a->values[j] = ((uint8_t *)view->buf)[j];
        } else return 0;
        return 1;
    }
    int list = PyList_CheckExact(rows), list2 = other && PyList_CheckExact(other);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = set_row_at(rows, list, i);
        if (PyTuple_GET_SIZE(field)) item = aggregate_field(item, field);
        int64_t x;
        if (!item || !aggregate_integer(item, &x)) return 0;
        if (indexed) {
            a->keys[i] = x;
            x = i;
        } else if (other) {
            int64_t y;
            if (!aggregate_integer(set_row_at(other, list2, i), &y)) return 0;
            if (flags & AG_DELTA) {
                if ((y < 0 && x > INT64_MAX+y) || (y > 0 && x < INT64_MIN+y)) return 0;
                x -= y;
            } else {
                a->keys[i] = x;
                x = y;
            }
        }
        a->values[i] = x;
    }
    return 1;
}

/* Bound the early-exit estimate to 64 probes and four leading rows.
 * Pointer equality and exact i64 extraction never invoke Python comparison. */
static int early_membership(PyObject *rows, PyObject *queries, size_t n, size_t m) {
    if (n < 4 || m < 4) return 0;
    /* With a 10% miss rate four probes are usually misleading. Exit on
     * the first counterexample. 0.9^64 is below 0.002 for iid probes. */
    size_t samples = m < 64 ? m : 64;
    for (size_t j = 0; j < samples; j++) {
        int early = 0;
        PyObject *probe = set_row_at(queries, PyList_CheckExact(queries), (Py_ssize_t)(j*(m-1)/(samples-1)));
        for (Py_ssize_t i = 0; i < 4; i++) {
            PyObject *row = set_row_at(rows, PyList_CheckExact(rows), i);
            int64_t a, b;
            if (row == probe || (aggregate_integer(row, &a) && aggregate_integer(probe, &b) && a == b)) {
                early++;
                break;
            }
        }
        if (!early) return 0;
    }
    return 1;
}

static int prepare_aggregate(PyObject *rows, PyObject *queries, PyObject *weights, int op, int flags,
                             EponaAggregate *a) {
    if (flags & AG_SINGLE) return single_snapshot(rows, queries, weights, flags, a);
    PyObject *field = NULL;
    if (flags & AG_FIELD) {
        if (!PyTuple_CheckExact(rows) || PyTuple_GET_SIZE(rows) != 2) return 0;
        field = PyTuple_GET_ITEM(rows, 1);
        if (!PyTuple_CheckExact(field) || PyTuple_GET_SIZE(field) > 3) return 0;
        rows = PyTuple_GET_ITEM(rows, 0);
    }
    double prepare, stock;
    if (!aggregate_cost(rows, queries, op, &prepare, &stock) || prepare >= 0.65 * stock)
        return 0;
    size_t n = a->n = (size_t)exact_sequence_size(rows);
    size_t m = a->m = (size_t)exact_sequence_size(queries);
    if ((op == AG_SEMI || op == AG_ANTI) && early_membership(rows, queries, n, m)) return 0;
    if (weights) {
        Py_ssize_t length = exact_sequence_size(weights);
        if (length <= 0) return 0;
        if ((size_t)length < n) {
            if (!aggregate_cost(weights, queries, op, &prepare, &stock) || prepare >= 0.65 * stock)
                return 0;
            a->n = n = (size_t)length;
        }
    }
    /* The caller owns the single allocation even on a late guard miss. */
    /* Plain factorizations need no parallel key or upper-bound column.
     * Keep their conversion loop independent of pair and weight decoding. */
    if ((op == AG_PRODUCT || op == AG_ADD || op == AG_QUADRATIC) &&
        !(flags & (AG_PAIRS | AG_COUNT | AG_ZIP))) {
        a->keys = PyMem_Malloc((n + m) * sizeof(int64_t));
        if (!a->keys) return 0;
        a->values = a->keys;
        a->queries = a->keys + n;
        a->upper = a->queries;
        int row_list = PyList_CheckExact(rows), query_list = PyList_CheckExact(queries);
        if (field) {
            for (size_t i = 0; i < n; i++) {
                PyObject *item = aggregate_field(set_row_at(rows, row_list, (Py_ssize_t)i), field);
                if (!item || !aggregate_integer(item, &a->values[i])) return 0;
            }
        } else {
            for (size_t i = 0; i < n; i++)
                if (!aggregate_integer(set_row_at(rows, row_list, (Py_ssize_t)i), &a->values[i])) return 0;
        }
        for (size_t i = 0; i < m; i++)
            if (!aggregate_integer(set_row_at(queries, query_list, (Py_ssize_t)i), &a->queries[i])) return 0;
        return 1;
    }
    /* For overlap keep starts and ends adjacent, followed by the weights. */
    size_t endpoints = op == AG_OVERLAP ? 2*n : n;
    a->keys = PyMem_Malloc((endpoints + n + 2*m) * sizeof(int64_t));
    if (!a->keys) return 0;
    a->values = a->keys + endpoints;
    a->queries = a->values + n;
    a->upper = a->queries + m;
    SetKey *table = NULL;
    size_t capacity = 1;
    PyTypeObject *family = NULL;
    if (op == AG_EQ || op >= AG_GROUP) {
        while (capacity < 2 * (n + m)) capacity *= 2;
        table = PyMem_Calloc(capacity, sizeof(*table));
        if (!table) return 0;
    }
    int ok = 0;
    for (int outer = 0; outer <= 1; outer++) {
        PyObject *domain = outer ? queries : rows;
        int list = PyList_CheckExact(domain);
        int pair = outer ? (op == AG_WINDOW || op == AG_VECTOR || op == AG_OVERLAP || op == AG_GROUP) : flags & AG_PAIRS;
        int64_t *keys = outer ? a->queries : a->keys;
        for (size_t i = 0; i < (outer ? m : n); i++) {
            PyObject *item = set_row_at(domain, list, (Py_ssize_t)i);
            PyObject *key = item, *value = item;
            if (!outer && weights) {
                value = set_row_at(weights, PyList_CheckExact(weights), (Py_ssize_t)i);
            } else if (pair) {
                int triple = !outer && op == AG_OVERLAP && !(flags & AG_COUNT);
                if (exact_sequence_size(item) != (triple ? 3 : 2)) goto done;
                key = set_row_at(item, PyList_CheckExact(item), 0);
                value = set_row_at(item, PyList_CheckExact(item), 1);
            }
            if (table) {
                if (!family) family = Py_TYPE(key);
                if (Py_TYPE(key) != family) goto done;
                if (PyLong_CheckExact(key)) {
                    int64_t ignored;
                    if (!aggregate_integer(key, &ignored)) goto done;
                } else if (!PyUnicode_CheckExact(key) && !PyBytes_CheckExact(key)) goto done;
                Py_hash_t hash = PyObject_Hash(key);
                uint32_t id;
                if (hash == -1 || set_key_id(table, capacity - 1, key, hash,
                                             &a->groups, &id) <= 0) goto done;
                keys[i] = id;
            } else if (!aggregate_integer(key, &keys[i])) goto done;
            if (!outer) {
                if (op == AG_OVERLAP) {
                    if (!pair || !aggregate_integer(value, &keys[n+i]) || keys[i] > keys[n+i]) goto done;
                    if (flags & AG_COUNT) a->values[i] = 1;
                    else if (!aggregate_integer(set_row_at(item, PyList_CheckExact(item), 2),
                                                &a->values[i])) goto done;
                } else if (flags & AG_COUNT) {
                    if (pair && !aggregate_integer(value, &a->values[i])) goto done;
                    a->values[i] = 1;
                } else if (!pair && !table && !weights) a->values[i] = keys[i];
                else if (!aggregate_integer(value, &a->values[i])) goto done;
            } else if (pair) {
                if (!aggregate_integer(value, &a->upper[i])) goto done;
                if (op == AG_OVERLAP && keys[i] > a->upper[i]) goto done;
            }
        }
    }
    ok = 1;
done:
    PyMem_Free(table);
    return ok;
}

static PyObject *py_aggregate_provider(PyObject *self, PyObject *ignored) {
    (void)self;
    (void)ignored;
    static EponaAggregateProvider provider = {prepare_aggregate};
    return PyCapsule_New(&provider, EPONA_AGGREGATE_PROVIDER, NULL);
}
