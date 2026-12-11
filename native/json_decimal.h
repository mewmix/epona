/* Stable ABI bridge for bounded default JSON and decimal conversion. */
#include <fenv.h>

extern int za_parse_decimal(const char *, size_t, double *);
extern size_t za_format_decimal(double, char *);

typedef enum {
    JSON_ENCODE_OPTIONS, JSON_ENCODE_ROOT, JSON_ENCODE_TYPE, JSON_ENCODE_STRING,
    JSON_ENCODE_NONFINITE, JSON_ENCODE_DEPTH, JSON_ENCODE_SIZE, JSON_ENCODE_NO_FLOAT,
    JSON_DECODE_TYPE, JSON_DECODE_LENGTH, JSON_DECODE_ROUNDING, JSON_DECODE_DECLINED,
    JSON_DECIMAL_REASON_COUNT,
} JsonDecimalReason;

static void json_decimal_reason(ModuleState *st, JsonDecimalReason reason) {
    if (st->json_decimal.detailed) st->json_decimal.reasons[reason]++;
}

static PyObject *decimal_fallback(PyObject *m) {
    ModuleState *st = PyModule_GetState(m);
    return Py_NewRef(st->guard_fallback);
}

static PyObject *try_decimal_value(PyObject *m, PyObject *arg, int fallback) {
    ModuleState *st = PyModule_GetState(m);
    if (fallback) st->json_decimal.decode_attempts++;
    JsonDecimalReason reason;
    if (!PyUnicode_CheckExact(arg)) {
        reason = JSON_DECODE_TYPE;
    } else if (PyUnicode_GetLength(arg) > 64) {
        reason = JSON_DECODE_LENGTH;
    } else if (fegetround() != FE_TONEAREST) {
        reason = JSON_DECODE_ROUNDING;
    } else {
        reason = JSON_DECODE_DECLINED;
        Py_ssize_t size;
        const char *text = PyUnicode_AsUTF8AndSize(arg, &size);
        if (!text) {
            if (!PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) return NULL;
            PyErr_Clear();
        } else {
            double value;
            if (za_parse_decimal(text, (size_t)size, &value)) {
                PyObject *result = PyFloat_FromDouble(value);
                if (result) {
                    st->decimal_reads++;
                    if (fallback) {
                        st->json_decimal.decode_hits++;
                        st->json_decimal.decode_bytes += (size_t)size;
                    }
                }
                return result;
            }
        }
    }
    if (!fallback) return decimal_fallback(m);
    st->json_decimal.decode_fallbacks++;
    json_decimal_reason(st, reason);
    return PyFloat_FromString(arg);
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
    JsonDecimalReason reason;
} DecimalJsonBuffer;

static int decimal_json_decline(DecimalJsonBuffer *b, JsonDecimalReason reason) {
    b->reason = reason;
    return 0;
}

/* A declined buffer has no visible side effects. Allocation errors keep their
 * Python exception, and the caller frees the buffer on all exits. */
static int decimal_json_append(DecimalJsonBuffer *b, const char *data, size_t size) {
    const size_t limit = 8 * 1024 * 1024;
    if (size > limit - b->length) return decimal_json_decline(b, JSON_ENCODE_SIZE);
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
        return decimal_json_decline(b, JSON_ENCODE_STRING);
    }
    for (Py_ssize_t i = 0; i < size; i++) {
        unsigned char c = (unsigned char)text[i];
        if (c < 32 || c >= 127 || c == '"' || c == '\\') return decimal_json_decline(b, JSON_ENCODE_STRING);
    }
    int rc = decimal_json_append(b, "\"", 1);
    if (rc > 0) rc = decimal_json_append(b, text, (size_t)size);
    if (rc > 0) rc = decimal_json_append(b, "\"", 1);
    return rc;
}

static int decimal_json_item(DecimalJsonBuffer *b, PyObject *obj, unsigned depth) {
    if (!obj) return -1;
    if (depth > 32) return decimal_json_decline(b, JSON_ENCODE_DEPTH);
    if (obj == Py_None) return decimal_json_append(b, "null", 4);
    if (obj == Py_True) return decimal_json_append(b, "true", 4);
    if (obj == Py_False) return decimal_json_append(b, "false", 5);
    if (PyUnicode_CheckExact(obj)) return decimal_json_string(b, obj);
    if (PyFloat_CheckExact(obj)) {
        char text[32];
        size_t size = za_format_decimal(PyFloat_AsDouble(obj), text);
        if (!size) return decimal_json_decline(b, JSON_ENCODE_NONFINITE);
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
            return decimal_json_decline(b, JSON_ENCODE_DEPTH);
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
            return decimal_json_decline(b, JSON_ENCODE_DEPTH);
        }
        Py_ssize_t pos = 0;
        PyObject *key, *value;
        const char *colon = b->compact ? ":" : ": ";
        int rc = decimal_json_append(b, "{", 1);
        int first = 1;
        while (rc > 0 && PyDict_Next(obj, &pos, &key, &value)) {
            if (!PyUnicode_CheckExact(key)) {
                rc = decimal_json_decline(b, JSON_ENCODE_TYPE);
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
    return decimal_json_decline(b, JSON_ENCODE_TYPE);
}

static PyObject *py_try_json_decimal_dump(PyObject *m, PyObject *args) {
    PyObject *obj;
    int compact;
    if (!PyArg_ParseTuple(args, "Op", &obj, &compact)) return NULL;
    ModuleState *st = PyModule_GetState(m);
    st->json_decimal.encode_attempts++;
    DecimalJsonBuffer buffer = {.compact = compact};
    int rc;
    if ((PyList_CheckExact(obj) && PyList_Size(obj) == 0) ||
            (PyTuple_CheckExact(obj) && PyTuple_Size(obj) == 0) ||
            (PyDict_CheckExact(obj) && PyDict_Size(obj) == 0)) {
        rc = decimal_json_decline(&buffer, JSON_ENCODE_NO_FLOAT);
    } else {
        rc = decimal_json_item(&buffer, obj, 0);
    }
    PyObject *result = NULL;
    if (rc > 0 && buffer.decimals) {
        result = PyUnicode_FromStringAndSize(buffer.text, (Py_ssize_t)buffer.length);
        if (result) {
            st->decimal_writes += buffer.decimals;
            st->json_decimal.encode_hits++;
            st->json_decimal.encode_bytes += buffer.length;
            st->json_decimal.encode_decimals += buffer.decimals;
        }
    } else if (rc >= 0) {
        st->json_decimal.encode_fallbacks++;
        json_decimal_reason(st, rc == 0 ? buffer.reason : JSON_ENCODE_NO_FLOAT);
        result = decimal_fallback(m);
    }
    PyMem_Free(buffer.text);
    return result;
}

static PyObject *py_json_decimal_diagnostics(PyObject *m, PyObject *arg) {
    int enabled = PyObject_IsTrue(arg);
    if (enabled < 0) return NULL;
    ModuleState *st = PyModule_GetState(m);
    int prev = st->json_decimal.detailed;
    st->json_decimal.detailed = enabled;
    return PyBool_FromLong(prev);
}

static PyObject *py_json_decimal_encode_skip(PyObject *m, PyObject *arg) {
    ModuleState *st = PyModule_GetState(m);
    json_decimal_reason(st, arg == Py_True ? JSON_ENCODE_ROOT : JSON_ENCODE_OPTIONS);
    Py_RETURN_NONE;
}

static PyObject *py_json_decimal_stats(PyObject *m, PyObject *unused) {
    static const char *const names[] = {
        "encode_options", "encode_root_representation", "encode_nested_representation", "encode_string_representation",
        "encode_nonfinite", "encode_depth", "encode_size", "encode_no_float",
        "decode_lexeme_representation", "decode_lexeme_length", "decode_rounding_mode", "decode_conversion_declined",
    };
    ModuleState *st = PyModule_GetState(m);
    _Static_assert(sizeof(names) / sizeof(names[0]) == JSON_DECIMAL_REASON_COUNT, "reason names");
    _Static_assert(sizeof(st->json_decimal.reasons) / sizeof(uint64_t) == JSON_DECIMAL_REASON_COUNT, "reason counters");
    PyObject *reasons = PyDict_New();
    if (!reasons) return NULL;
    for (size_t i = 0; i < JSON_DECIMAL_REASON_COUNT; i++) {
        PyObject *value = PyLong_FromUnsignedLongLong(st->json_decimal.reasons[i]);
        if (!value || PyDict_SetItemString(reasons, names[i], value) < 0) {
            Py_XDECREF(value);
            Py_DECREF(reasons);
            return NULL;
        }
        Py_DECREF(value);
    }
    return Py_BuildValue("{sK,sK,sK,sK,sK,sK,sK,sK,sK,sN}",
        "encode_attempts", (unsigned long long)st->json_decimal.encode_attempts,
        "encode_hits", (unsigned long long)st->json_decimal.encode_hits,
        "encode_fallbacks", (unsigned long long)st->json_decimal.encode_fallbacks,
        "encode_bytes", (unsigned long long)st->json_decimal.encode_bytes,
        "encode_decimals", (unsigned long long)st->json_decimal.encode_decimals,
        "decode_attempts", (unsigned long long)st->json_decimal.decode_attempts,
        "decode_hits", (unsigned long long)st->json_decimal.decode_hits,
        "decode_fallbacks", (unsigned long long)st->json_decimal.decode_fallbacks,
        "decode_bytes", (unsigned long long)st->json_decimal.decode_bytes,
        "reasons", reasons);
}

static PyObject *py_decimal_counts(PyObject *m, PyObject *unused) {
    ModuleState *st = PyModule_GetState(m);
    return Py_BuildValue("(KK)", (unsigned long long)st->decimal_reads, (unsigned long long)st->decimal_writes);
}
