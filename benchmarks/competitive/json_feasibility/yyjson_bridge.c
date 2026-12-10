/* Research bridge for timing yyjson with full CPython object conversion. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdlib.h>
#include "yyjson.h"

static PyObject *to_python(yyjson_val *value) {
    if (yyjson_is_str(value)) {
        return PyUnicode_DecodeUTF8(yyjson_get_str(value), (Py_ssize_t)yyjson_get_len(value), "strict");
    }
    if (yyjson_is_uint(value)) return PyLong_FromUnsignedLongLong(yyjson_get_uint(value));
    if (yyjson_is_sint(value)) return PyLong_FromLongLong(yyjson_get_sint(value));
    if (yyjson_is_real(value)) return PyFloat_FromDouble(yyjson_get_real(value));
    if (yyjson_is_bool(value)) return PyBool_FromLong(yyjson_get_bool(value));
    if (yyjson_is_null(value)) return Py_NewRef(Py_None);
    if (Py_EnterRecursiveCall(" while materializing a yyjson document")) return NULL;
    PyObject *out;
    size_t i, n;
    yyjson_val *item;
    if (yyjson_is_arr(value)) {
        out = PyList_New((Py_ssize_t)yyjson_arr_size(value));
        if (out) {
            yyjson_arr_foreach(value, i, n, item) {
                PyObject *child = to_python(item);
                if (!child) { Py_CLEAR(out); break; }
                PyList_SET_ITEM(out, (Py_ssize_t)i, child);
            }
        }
    } else {
        out = PyDict_New();
        if (out) {
            yyjson_val *key;
            yyjson_obj_foreach(value, i, n, key, item) {
                PyObject *name = to_python(key);
                PyObject *child = name ? to_python(item) : NULL;
                int status = child ? PyDict_SetItem(out, name, child) : -1;
                Py_XDECREF(name);
                Py_XDECREF(child);
                if (status < 0) { Py_CLEAR(out); break; }
            }
        }
    }
    Py_LeaveRecursiveCall();
    return out;
}

static yyjson_mut_val *from_python(yyjson_mut_doc *doc, PyObject *obj) {
    if (obj == Py_None) return yyjson_mut_null(doc);
    if (PyBool_Check(obj)) return yyjson_mut_bool(doc, obj == Py_True);
    if (PyUnicode_CheckExact(obj)) {
        Py_ssize_t length;
        const char *text = PyUnicode_AsUTF8AndSize(obj, &length);
        return text ? yyjson_mut_strn(doc, text, (size_t)length) : NULL;
    }
    if (PyLong_CheckExact(obj)) {
        int overflow = 0;
        long long v = PyLong_AsLongLongAndOverflow(obj, &overflow);
        if (!overflow && !PyErr_Occurred()) return yyjson_mut_sint(doc, v);
        if (overflow > 0) {
            unsigned long long u = PyLong_AsUnsignedLongLong(obj);
            if (!PyErr_Occurred()) return yyjson_mut_uint(doc, u);
        }
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_OverflowError, "integer outside yyjson benchmark domain");
        return NULL;
    }
    if (PyFloat_CheckExact(obj)) return yyjson_mut_real(doc, PyFloat_AS_DOUBLE(obj));
    if (Py_EnterRecursiveCall(" while building a yyjson document")) return NULL;
    yyjson_mut_val *out;
    if (PyList_CheckExact(obj) || PyTuple_CheckExact(obj)) {
        int list = PyList_CheckExact(obj);
        Py_ssize_t n = list ? PyList_GET_SIZE(obj) : PyTuple_GET_SIZE(obj);
        out = yyjson_mut_arr(doc);
        for (Py_ssize_t i = 0; out && i < n; i++) {
            PyObject *item = list ? PyList_GET_ITEM(obj, i) : PyTuple_GET_ITEM(obj, i);
            yyjson_mut_val *child = from_python(doc, item);
            if (!child || !yyjson_mut_arr_append(out, child)) out = NULL;
        }
    } else if (PyDict_CheckExact(obj)) {
        out = yyjson_mut_obj(doc);
        Py_ssize_t pos = 0;
        PyObject *key, *value;
        while (out && PyDict_Next(obj, &pos, &key, &value)) {
            if (!PyUnicode_CheckExact(key)) {
                PyErr_SetString(PyExc_TypeError, "yyjson benchmark requires string keys");
                out = NULL;
                break;
            }
            yyjson_mut_val *name = from_python(doc, key);
            yyjson_mut_val *child = name ? from_python(doc, value) : NULL;
            if (!child || !yyjson_mut_obj_add(out, name, child)) out = NULL;
        }
    } else {
        PyErr_SetString(PyExc_TypeError, "unsupported yyjson benchmark input");
        out = NULL;
    }
    Py_LeaveRecursiveCall();
    return out;
}

static PyObject *read_json(PyObject *obj, int materialize) {
    Py_ssize_t size;
    const char *text = PyUnicode_AsUTF8AndSize(obj, &size);
    if (!text) return NULL;
    yyjson_read_err error;
    yyjson_doc *doc = yyjson_read_opts((char *)text, (size_t)size, 0, NULL, &error);
    if (!doc) {
        PyErr_Format(PyExc_ValueError, "%s at byte %zu", error.msg, error.pos);
        return NULL;
    }
    PyObject *out = materialize ? to_python(yyjson_doc_get_root(doc)) : Py_NewRef(Py_None);
    yyjson_doc_free(doc);
    return out;
}

static PyObject *loads(PyObject *self, PyObject *obj) { return read_json(obj, 1); }
static PyObject *parse_only(PyObject *self, PyObject *obj) { return read_json(obj, 0); }

static PyObject *dumps(PyObject *self, PyObject *obj) {
    yyjson_mut_doc *doc = yyjson_mut_doc_new(NULL);
    if (!doc) return PyErr_NoMemory();
    yyjson_mut_val *root = from_python(doc, obj);
    if (!root) {
        yyjson_mut_doc_free(doc);
        return PyErr_Occurred() ? NULL : PyErr_NoMemory();
    }
    yyjson_mut_doc_set_root(doc, root);
    size_t length;
    yyjson_write_err error;
    char *text = yyjson_mut_write_opts(doc, 0, NULL, &length, &error);
    yyjson_mut_doc_free(doc);
    if (!text) {
        PyErr_SetString(PyExc_ValueError, error.msg);
        return NULL;
    }
    PyObject *out = PyUnicode_DecodeUTF8(text, (Py_ssize_t)length, "strict");
    free(text);
    return out;
}

static PyMethodDef methods[] = {
    {"loads", loads, METH_O, NULL},
    {"dumps", dumps, METH_O, NULL},
    {"parse_only", parse_only, METH_O, NULL},
    {NULL, NULL, 0, NULL},
};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "yyjson_bridge", NULL, -1, methods};
PyMODINIT_FUNC PyInit_yyjson_bridge(void) { return PyModule_Create(&module); }
