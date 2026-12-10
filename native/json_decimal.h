/* Stable ABI bridge for bounded default JSON and decimal conversion. */
#include <fenv.h>

extern int za_parse_decimal(const char *, size_t, double *);
extern size_t za_format_decimal(double, char *);

static PyObject *decimal_fallback(PyObject *m) {
    ModuleState *st = PyModule_GetState(m);
    return Py_NewRef(st->guard_fallback);
}

static PyObject *try_decimal_value(PyObject *m, PyObject *arg, int fallback) {
    if (PyUnicode_CheckExact(arg) && PyUnicode_GetLength(arg) <= 64 && fegetround() == FE_TONEAREST) {
        Py_ssize_t size;
        const char *text = PyUnicode_AsUTF8AndSize(arg, &size);
        if (!text) {
            if (!PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) return NULL;
            PyErr_Clear();
        } else {
            double value;
            if (za_parse_decimal(text, (size_t)size, &value)) {
                ModuleState *st = PyModule_GetState(m);
                st->decimal_reads++;
                return PyFloat_FromDouble(value);
            }
        }
    }
    return fallback ? PyFloat_FromString(arg) : decimal_fallback(m);
}

static PyObject *py_try_parse_decimal(PyObject *m, PyObject *arg) {
    return try_decimal_value(m, arg, 0);
}

static PyObject *py_json_parse_decimal(PyObject *m, PyObject *arg) {
    return try_decimal_value(m, arg, 1);
}

static PyObject *py_try_format_decimal(PyObject *m, PyObject *arg) {
    if (!PyFloat_CheckExact(arg)) return decimal_fallback(m);
    char text[32];
    size_t size = za_format_decimal(PyFloat_AsDouble(arg), text);
    return size ? PyUnicode_FromStringAndSize(text, (Py_ssize_t)size) : decimal_fallback(m);
}

typedef struct {
    char *text;
    size_t length;
    size_t capacity;
    int compact;
    uint64_t decimals;
} DecimalJsonBuffer;

/* A declined buffer has no visible side effects. Allocation errors keep their
 * Python exception, and the caller frees the buffer on all exits. */
static int decimal_json_append(DecimalJsonBuffer *b, const char *data, size_t size) {
    const size_t limit = 8 * 1024 * 1024;
    if (size > limit - b->length) return 0;
    size_t need = b->length + size;
    if (need > b->capacity) {
        size_t capacity = b->capacity ? b->capacity : 256;
        while (capacity < need) capacity *= 2;
        char *text = PyMem_Realloc(b->text, capacity);
        if (!text) {
            PyErr_NoMemory();
            return -1;
        }
        b->text = text;
        b->capacity = capacity;
    }
    memcpy(b->text + b->length, data, size);
    b->length = need;
    return 1;
}

static int decimal_json_string(DecimalJsonBuffer *b, PyObject *arg) {
    Py_ssize_t size;
    const char *text = PyUnicode_AsUTF8AndSize(arg, &size);
    if (!text) {
        if (!PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) return -1;
        PyErr_Clear();
        return 0;
    }
    for (Py_ssize_t i = 0; i < size; i++) {
        unsigned char c = (unsigned char)text[i];
        if (c < 32 || c >= 127 || c == '"' || c == '\\') return 0;
    }
    int rc = decimal_json_append(b, "\"", 1);
    if (rc > 0) rc = decimal_json_append(b, text, (size_t)size);
    if (rc > 0) rc = decimal_json_append(b, "\"", 1);
    return rc;
}

static int decimal_json_item(DecimalJsonBuffer *b, PyObject *obj, unsigned depth) {
    if (!obj) return -1;
    if (depth > 32) return 0;
    if (obj == Py_None) return decimal_json_append(b, "null", 4);
    if (obj == Py_True) return decimal_json_append(b, "true", 4);
    if (obj == Py_False) return decimal_json_append(b, "false", 5);
    if (PyUnicode_CheckExact(obj)) return decimal_json_string(b, obj);
    if (PyFloat_CheckExact(obj)) {
        char text[32];
        size_t size = za_format_decimal(PyFloat_AsDouble(obj), text);
        if (!size) return 0;
        b->decimals++;
        return decimal_json_append(b, text, size);
    }
    if (PyLong_CheckExact(obj)) {
        PyObject *digits = PyObject_Str(obj);
        if (!digits) return -1;
        Py_ssize_t size;
        const char *text = PyUnicode_AsUTF8AndSize(digits, &size);
        int rc = text ? decimal_json_append(b, text, (size_t)size) : -1;
        Py_DECREF(digits);
        return rc;
    }

    const char *comma = b->compact ? "," : ", ";
    const size_t separator_size = b->compact ? 1 : 2;
    int is_list = PyList_CheckExact(obj);
    if (is_list || PyTuple_CheckExact(obj)) {
        if (Py_EnterRecursiveCall(" while encoding a JSON object")) {
            PyErr_Clear();
            return 0;
        }
        Py_ssize_t size = is_list ? PyList_Size(obj) : PyTuple_Size(obj);
        int rc = decimal_json_append(b, "[", 1);
        for (Py_ssize_t i = 0; rc > 0 && i < size; i++) {
            if (i) rc = decimal_json_append(b, comma, separator_size);
            if (rc > 0)
                rc = decimal_json_item(b, is_list ? PyList_GetItem(obj, i) : PyTuple_GetItem(obj, i), depth + 1);
        }
        Py_LeaveRecursiveCall();
        return rc > 0 ? decimal_json_append(b, "]", 1) : rc;
    }
    if (PyDict_CheckExact(obj)) {
        if (Py_EnterRecursiveCall(" while encoding a JSON object")) {
            PyErr_Clear();
            return 0;
        }
        Py_ssize_t pos = 0;
        PyObject *key, *value;
        const char *colon = b->compact ? ":" : ": ";
        int rc = decimal_json_append(b, "{", 1);
        int first = 1;
        while (rc > 0 && PyDict_Next(obj, &pos, &key, &value)) {
            if (!PyUnicode_CheckExact(key)) {
                rc = 0;
                break;
            }
            if (!first) rc = decimal_json_append(b, comma, separator_size);
            first = 0;
            if (rc > 0) rc = decimal_json_string(b, key);
            if (rc > 0) rc = decimal_json_append(b, colon, separator_size);
            if (rc > 0) rc = decimal_json_item(b, value, depth + 1);
        }
        Py_LeaveRecursiveCall();
        return rc > 0 ? decimal_json_append(b, "}", 1) : rc;
    }
    return 0;
}

static PyObject *py_try_json_decimal_dump(PyObject *m, PyObject *args) {
    PyObject *obj;
    int compact;
    if (!PyArg_ParseTuple(args, "Op", &obj, &compact)) return NULL;
    DecimalJsonBuffer buffer = {.compact = compact};
    int rc = decimal_json_item(&buffer, obj, 0);
    PyObject *result = NULL;
    if (rc > 0 && buffer.decimals) {
        result = PyUnicode_FromStringAndSize(buffer.text, (Py_ssize_t)buffer.length);
        if (result) {
            ModuleState *st = PyModule_GetState(m);
            st->decimal_writes += buffer.decimals;
        }
    } else if (rc >= 0) {
        result = decimal_fallback(m);
    }
    PyMem_Free(buffer.text);
    return result;
}

static PyObject *py_decimal_counts(PyObject *m, PyObject *unused) {
    ModuleState *st = PyModule_GetState(m);
    return Py_BuildValue("(KK)", (unsigned long long)st->decimal_reads, (unsigned long long)st->decimal_writes);
}
