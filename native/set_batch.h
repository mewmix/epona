/* Included in the abi3 core. Pair plans contain only normalized indices. */
#define SET_PAIRS_CAPSULE "epona.set_pairs.v1"
#define SET_PAIR_LIMIT (1024u * 1024u)

typedef struct { uint32_t a, b; } SetPair;
typedef struct {
    size_t rows, count;
    SetPair pairs[];
} SetPairPlan;

static void release_set_pairs(PyObject *capsule) {
    PyMem_Free(PyCapsule_GetPointer(capsule, SET_PAIRS_CAPSULE));
}

static int set_pair_index(PyObject *obj, Py_ssize_t rows, uint32_t *out) {
    if (!PyLong_CheckExact(obj) && !PyBool_Check(obj)) return 0;
    int overflow;
    long long index = PyLong_AsLongLongAndOverflow(obj, &overflow);
    if (overflow || index < -rows || index >= rows) return 0;
    *out = (uint32_t)(index < 0 ? index + rows : index);
    return 1;
}

static PyObject *make_set_pairs(PyObject *values, Py_ssize_t rows) {
    int list = PyList_CheckExact(values);
    if ((!list && !PyTuple_CheckExact(values)) || rows < 0 || rows > UINT32_MAX) Py_RETURN_NONE;
    Py_ssize_t count = list ? PyList_Size(values) : PyTuple_Size(values);
    if (count > SET_PAIR_LIMIT) Py_RETURN_NONE;
    SetPairPlan *plan = PyMem_Malloc(sizeof(*plan) + (size_t)count * sizeof(SetPair));
    if (!plan) return PyErr_NoMemory();
    plan->rows = (size_t)rows;
    plan->count = (size_t)count;
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *item = list ? PyList_GetItem(values, i) : PyTuple_GetItem(values, i);
        int item_list = PyList_CheckExact(item);
        if (item_list ? PyList_Size(item) != 2 : !PyTuple_CheckExact(item) || PyTuple_Size(item) != 2)
            goto reject;
        PyObject *a = item_list ? PyList_GetItem(item, 0) : PyTuple_GetItem(item, 0);
        PyObject *b = item_list ? PyList_GetItem(item, 1) : PyTuple_GetItem(item, 1);
        if (!set_pair_index(a, rows, &plan->pairs[i].a) || !set_pair_index(b, rows, &plan->pairs[i].b))
            goto reject;
    }
    PyObject *capsule = PyCapsule_New(plan, SET_PAIRS_CAPSULE, release_set_pairs);
    if (!capsule) PyMem_Free(plan);
    return capsule;
reject:
    PyMem_Free(plan);
    if (PyErr_Occurred()) return NULL;
    Py_RETURN_NONE;
}

static PyObject *py_set_pairs(PyObject *m, PyObject *args) {
    (void)m;
    PyObject *values;
    Py_ssize_t rows;
    if (!PyArg_ParseTuple(args, "On:_set_pairs", &values, &rows)) return NULL;
    return make_set_pairs(values, rows);
}

extern void epona_dense_set_batch(const uint64_t *, size_t, size_t, const uint32_t *,
                                  const SetPair *, size_t, uint32_t *, int, int);

#include "set_adaptive.h"

static PyObject *run_set_batch(PyObject *snapshot, PyObject *pairs, int op, int vector, int mode) {
    const EponaSetRows *rows = PyCapsule_GetPointer(snapshot, EPONA_SET_ROWS_CAPSULE);
    if (!rows) return NULL;
    const SetPairPlan *plan = PyCapsule_GetPointer(pairs, SET_PAIRS_CAPSULE);
    if (!plan) return NULL;
    if (rows->rows != plan->rows || op < 0 || op > 6 || mode < SET_AUTO || mode > SET_HYBRID ||
        (op != 0 && mode >= SET_INVERTED) ||
        (rows->dense && mode > SET_DENSE)) {
        PyErr_SetString(PyExc_ValueError, "incompatible set batch");
        return NULL;
    }
    uint32_t *results = PyMem_Malloc(plan->count * sizeof(*results));
    if (!results) return PyErr_NoMemory();
    if (rows->dense) {
        epona_dense_set_batch(rows->dense, rows->rows, rows->words, rows->offsets,
                              plan->pairs, plan->count, results, op, vector);
    } else {
        int status = execute_adaptive_batch(rows, plan, results, op, mode, vector);
        if (status <= 0) {
            PyMem_Free(results);
            if (status < 0) return NULL;
            Py_RETURN_NONE;
        }
    }
    PyObject *output = PyList_New((Py_ssize_t)plan->count);
    if (!output) goto done;
    for (size_t i = 0; i < plan->count; i++) {
        PyObject *item = op >= 4 ? PyBool_FromLong(results[i]) : PyLong_FromUnsignedLong(results[i]);
        if (!item || PyList_SetItem(output, (Py_ssize_t)i, item) < 0) {
            Py_CLEAR(output);
            break;
        }
    }
done:
    PyMem_Free(results);
    return output;
}

static PyObject *py_set_batch(PyObject *m, PyObject *args) {
    (void)m;
    PyObject *snapshot, *pairs;
    int op = 0, vector = 1, mode = SET_AUTO;
    if (!PyArg_ParseTuple(args, "OO|ipi:_set_batch", &snapshot, &pairs, &op, &vector, &mode)) return NULL;
    return run_set_batch(snapshot, pairs, op, vector, mode);
}

PyObject *za_return_fallback(PyObject *module);

static PyObject *py_set_region(PyObject *m, PyObject *args) {
    PyObject *capsule, *values, *pairs;
    int op;
    if (!PyArg_ParseTuple(args, "OOOi:_set_region", &capsule, &values, &pairs, &op)) return NULL;
    const EponaSetProvider *provider = PyCapsule_GetPointer(capsule, EPONA_SET_PROVIDER_CAPSULE);
    if (!provider) return NULL;
    double preparation, stock;
    int eligible = provider->estimate(values, pairs, op, &preparation, &stock);
    if (eligible < 0) return NULL;
    if (!eligible || preparation >= 0.65 * stock) return za_return_fallback(m);
    Py_ssize_t count = PyList_CheckExact(values) ? PyList_Size(values) : PyTuple_Size(values);
    PyObject *plan = make_set_pairs(pairs, count);
    if (!plan) {
        if (!PyErr_ExceptionMatches(PyExc_MemoryError)) return NULL;
        PyErr_Clear();
        return za_return_fallback(m);
    }
    if (plan == Py_None) {
        Py_DECREF(plan);
        return za_return_fallback(m);
    }
    PyObject *snapshot = provider->prepare(values, 0);
    PyObject *output = NULL;
    if (snapshot != NULL) {
        output = snapshot == Py_None ? za_return_fallback(m) : run_set_batch(snapshot, plan, op, 1, SET_AUTO);
        Py_DECREF(snapshot);
    }
    Py_DECREF(plan);
    if (!output && PyErr_ExceptionMatches(PyExc_MemoryError)) {
        PyErr_Clear();
        return za_return_fallback(m);
    }
    if (output == Py_None) {
        Py_DECREF(output);
        return za_return_fallback(m);
    }
    return output;
}
