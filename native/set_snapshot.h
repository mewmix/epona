/* Included only in the version-specific GIL-enabled hook. */
#include "set_rows.h"

#define SET_MEMBER_LIMIT (1024u * 1024u)
#define SET_SLOT_LIMIT (8u * SET_MEMBER_LIMIT)

typedef struct {
    PyObject *key;
    Py_hash_t hash;
    uint32_t id;
} SetKey;

static void free_set_rows(EponaSetRows *rows) {
    PyMem_Free(rows->offsets);
    PyMem_Free(rows->ids);
    PyMem_Free(rows->dense);
    PyMem_Free(rows);
}

static void release_set_rows(PyObject *capsule) {
    free_set_rows(PyCapsule_GetPointer(capsule, EPONA_SET_ROWS_CAPSULE));
}

static PyObject *set_row_at(PyObject *outer, int list, Py_ssize_t index) {
    return list ? PyList_GET_ITEM(outer, index) : PyTuple_GET_ITEM(outer, index);
}

static Py_ssize_t exact_sequence_size(PyObject *value) {
    if (PyList_CheckExact(value)) return PyList_GET_SIZE(value);
    if (PyTuple_CheckExact(value)) return PyTuple_GET_SIZE(value);
    return -1;
}

static int set_row_counts(PyObject *outer, Py_ssize_t count, size_t *members, size_t *slots) {
    int list = PyList_CheckExact(outer);
    *members = *slots = 0;
    if (count < 0 || count > SET_MEMBER_LIMIT) return 0;
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *row = set_row_at(outer, list, i);
        if (!PyAnySet_CheckExact(row)) return 0;
        size_t used = (size_t)PySet_GET_SIZE(row);
        if (!used) continue;
        size_t capacity = (size_t)((PySetObject *)row)->mask + 1;
        if (used > SET_MEMBER_LIMIT - *members || capacity > SET_SLOT_LIMIT - *slots) return 0;
        *members += used;
        *slots += capacity;
    }
    return 1;
}

static Py_ssize_t sample_pair_index(PyObject *object, Py_ssize_t rows) {
    if (!PyLong_CheckExact(object) && !PyBool_Check(object)) return -1;
    int overflow;
    long long index = PyLong_AsLongLongAndOverflow(object, &overflow);
    if (overflow || index < -rows || index >= rows) return -1;
    return (Py_ssize_t)(index < 0 ? index + rows : index);
}

static int estimate_set_admission(PyObject *outer, PyObject *pairs, int op,
                                  double *preparation, double *stock) {
    Py_ssize_t rows = exact_sequence_size(outer), count = exact_sequence_size(pairs);
    size_t members, slots;
    if (count < 16 || count > SET_MEMBER_LIMIT || op < 0 || op > 6 ||
        !set_row_counts(outer, rows, &members, &slots)) return 0;
    size_t work = 0;
    Py_ssize_t sample = count < 64 ? count : 64;
    int row_list = PyList_CheckExact(outer), pair_list = PyList_CheckExact(pairs);
    for (Py_ssize_t i = 0; i < sample; i++) {
        PyObject *pair = set_row_at(pairs, pair_list, i * count / sample);
        if (exact_sequence_size(pair) != 2) return 0;
        int item_list = PyList_CheckExact(pair);
        Py_ssize_t ai = sample_pair_index(set_row_at(pair, item_list, 0), rows);
        Py_ssize_t bi = sample_pair_index(set_row_at(pair, item_list, 1), rows);
        if (ai < 0 || bi < 0) return PyErr_Occurred() ? -1 : 0;
        size_t a = PySet_GET_SIZE(set_row_at(outer, row_list, ai));
        size_t b = PySet_GET_SIZE(set_row_at(outer, row_list, bi));
        size_t small = a < b ? a : b;
        if (op >= 4) work += small < 8 ? small : 8;
        else if (op == 1 || op == 2) work += a + b;
        else if (op == 3) work += a;
        else work += small;
    }
    *preparation = 5000.0 + 40.0 * members + 1.5 * slots + 20.0 * rows + 14.0 * count;
    *stock = count * (60.0 + 23.0 * work / sample);
    return 1;
}

static PyObject *py_set_admission(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *outer, *pairs;
    int op;
    if (!PyArg_ParseTuple(args, "OOi:_set_admission", &outer, &pairs, &op)) return NULL;
    double preparation, stock;
    int status = estimate_set_admission(outer, pairs, op, &preparation, &stock);
    if (status < 0) return NULL;
    if (!status) Py_RETURN_NONE;
    return Py_BuildValue("(dd)", preparation, stock);
}

static int set_key_id(SetKey *table, size_t mask, PyObject *key, Py_hash_t hash,
                      size_t *universe, uint32_t *id) {
    size_t perturb = (size_t)hash;
    size_t slot = perturb & mask;
    /* Limit adversarial same-hash and clustered workloads. */
    for (unsigned probe = 0; probe < 64; probe++, slot = (slot * 5 + 1 + (perturb >>= 5)) & mask) {
        SetKey *entry = &table[slot];
        if (entry->key == NULL) {
            entry->key = key;
            entry->hash = hash;
            entry->id = (uint32_t)(*universe)++;
        } else if (entry->hash != hash) {
            continue;
        } else if (entry->key != key) {
            int equal = PyObject_RichCompareBool(entry->key, key, Py_EQ);
            if (equal < 0) return -1;
            if (!equal) continue;
        }
        *id = entry->id;
        return 1;
    }
    return 0;
}

/* Returns None for guard misses. No Python objects are allocated or retained
 * during traversal, and exact key type checks rule out arbitrary Python calls. */
static PyObject *prepare_set_rows(PyObject *outer, int dense) {
    int list = PyList_CheckExact(outer);
    Py_ssize_t count = exact_sequence_size(outer);
    size_t members = 0, slots = 0;
    if (!set_row_counts(outer, count, &members, &slots)) Py_RETURN_NONE;

    EponaSetRows *rows = PyMem_Calloc(1, sizeof(*rows));
    if (!rows) return PyErr_NoMemory();
    rows->rows = (size_t)count;
    rows->members = members;
    rows->offsets = PyMem_Malloc((rows->rows + 1) * sizeof(*rows->offsets));
    rows->ids = PyMem_Malloc(members * sizeof(*rows->ids));
    size_t table_size = 1;
    while (table_size < members * 2) table_size *= 2;
    SetKey *table = PyMem_Calloc(table_size, sizeof(*table));
    PyObject *result = NULL;
    if (!rows->offsets || !rows->ids || !table) {
        PyErr_NoMemory();
        goto done;
    }

    size_t offset = 0;
    PyTypeObject *family = NULL;
    for (Py_ssize_t i = 0; i < count; i++) {
        PySetObject *row = (PySetObject *)set_row_at(outer, list, i);
        rows->offsets[i] = (uint32_t)offset;
        if (!PySet_GET_SIZE((PyObject *)row)) continue;
        for (Py_ssize_t j = 0; j <= row->mask; j++) {
            const setentry *entry = &row->table[j];
            if (!entry->key || entry->hash == -1) continue;
            PyTypeObject *type = Py_TYPE(entry->key);
            if (type == &PyBool_Type) type = &PyLong_Type;
            if (family == NULL && (type == &PyUnicode_Type || type == &PyBytes_Type ||
                                   type == &PyLong_Type)) family = type;
            if (type != family) goto done;
            if (type == &PyLong_Type) {
                int overflow;
                (void)PyLong_AsLongLongAndOverflow(entry->key, &overflow);
                if (overflow || PyErr_Occurred()) goto done;
            }
            if (set_key_id(table, table_size - 1, entry->key, entry->hash,
                           &rows->universe, &rows->ids[offset]) <= 0) goto done;
            offset++;
        }
    }
    rows->offsets[count] = (uint32_t)offset;
    PyMem_Free(table);
    table = NULL;

    if (dense) {
        rows->words = ((rows->universe + 127) / 128) * 2;
        if (rows->words && rows->rows > EPONA_SET_ROWS_BUDGET / sizeof(uint64_t) / rows->words)
            goto done;
        rows->dense = PyMem_Calloc(rows->rows * rows->words, sizeof(*rows->dense));
        if (!rows->dense) {
            PyErr_NoMemory();
            goto done;
        }
        for (size_t i = 0; i < rows->rows; i++) {
            uint64_t *row = rows->dense + i * rows->words;
            for (size_t j = rows->offsets[i]; j < rows->offsets[i + 1]; j++) {
                uint32_t id = rows->ids[j];
                row[id >> 6] |= UINT64_C(1) << (id & 63);
            }
        }
        PyMem_Free(rows->ids);
        rows->ids = NULL;
    }
    result = PyCapsule_New(rows, EPONA_SET_ROWS_CAPSULE, release_set_rows);
done:
    PyMem_Free(table);
    if (result) return result;
    free_set_rows(rows);
    if (PyErr_Occurred()) return NULL;
    Py_RETURN_NONE;
}

static PyObject *py_prepare_set_rows(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *outer;
    int dense;
    if (!PyArg_ParseTuple(args, "Op:_prepare_set_rows", &outer, &dense)) return NULL;
    return prepare_set_rows(outer, dense);
}

static PyObject *py_set_provider(PyObject *self, PyObject *ignored) {
    (void)self;
    (void)ignored;
    static EponaSetProvider provider = {prepare_set_rows, estimate_set_admission};
    return PyCapsule_New(&provider, EPONA_SET_PROVIDER_CAPSULE, NULL);
}
