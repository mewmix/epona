#include "json_bridge.h"
#include "vendor/simdjson/simdjson.h"
#include <cstring>
#include <memory>
#include <new>

namespace {
namespace dom = simdjson::dom;
using Kind = dom::element_type;
constexpr size_t limit = 8u << 20;
constexpr size_t retained = 2u << 20;

// Only native storage survives a call. No cached borrowed Python pointers.
// Oversized documents get a temporary parser. Re-entry never invalidates
// the outstanding tape, including during finalizers or allocator callbacks.
struct Pool {
    dom::parser parser;
    bool busy = false;
};
thread_local Pool pool;
struct Metrics {
    unsigned long long parsed, declined, materialized, projected, reused;
};
Metrics metrics{}; // GIL held on supported interpreters

struct Lease {
    dom::parser temporary;
    dom::element root;
    bool owns = false;
    Lease() = default;
    Lease(const Lease&) = delete;
    ~Lease() { if (owns) pool.busy = false; }

    bool parse(PyObject *source) {
        if (pool.busy) return false;
        pool.busy = owns = true;
        Py_ssize_t n;
        const char *data;
        if (PyUnicode_CheckExact(source)) {
            if (PyUnicode_GET_LENGTH(source) > Py_ssize_t(limit)) return false;
            data = PyUnicode_AsUTF8AndSize(source, &n);
            if (!data) {
                if (PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) PyErr_Clear();
                return false;
            }
        } else if (PyBytes_CheckExact(source)) {
            data = PyBytes_AS_STRING(source);
            n = PyBytes_GET_SIZE(source);
        } else return false;
        // A leading BOM has different semantics for str and bytes. The
        // standard library also detects UTF-16/32 from the first code units.
        if (!n || size_t(n) > limit || (data[0] != '[' && data[0] != '{')) return false;
        auto &parser = size_t(n) <= retained ? pool.parser : temporary;
        if (parser.capacity() >= size_t(n)) ++metrics.reused;
        // true requests a padded copy. Never read past Python-owned input.
        if (parser.parse(data, size_t(n), true).get(root)) return false;
        ++metrics.parsed;
        return true;
    }
};

template<class Action>
bool visit(PyObject *source, Action action) noexcept {
    try {
        Lease lease;
        if (lease.parse(source) && action(lease.root)) return true;
    } catch (const std::bad_alloc &) {
        PyErr_NoMemory();
    } catch (...) {
        // No exception crosses into C. Defer all JSON diagnostics to Python.
    }
    ++metrics.declined;
    return false;
}
} // namespace

extern "C" PyObject *ep_json_validate(PyObject *, PyObject *source) {
    bool ok = visit(source, [](dom::element) {return true;});
    if (PyErr_Occurred()) return nullptr;
    return PyBool_FromLong(ok);
}

extern "C" PyObject *ep_json_stats(PyObject *, PyObject *) {
    return Py_BuildValue("{sK,sK,sK,sK,sK}",
        "parsed", metrics.parsed, "declined", metrics.declined,
        "materialized", metrics.materialized, "projected", metrics.projected,
        "reused", metrics.reused);
}

namespace {
// Keep repeated names identical within a document, never across documents.
// The tiny front cache is borrowed from memo, including on hash collisions.
struct Materializer {
    struct Slot {
        std::string_view bytes;
        PyObject *key = nullptr;
    };
    Slot cache[128]{};
    PyObject *memo = PyDict_New();
    ~Materializer() { Py_XDECREF(memo); }

    static PyObject *text(std::string_view s) {
        return PyUnicode_DecodeUTF8(s.data(), Py_ssize_t(s.size()), nullptr);
    }

    PyObject *key(std::string_view s) {
        size_t i = s.empty() ? 0 : s.size()*17 + uint8_t(s.front())*7 + uint8_t(s.back());
        Slot &slot = cache[i % 128];
        if (slot.key && slot.bytes == s) return slot.key;
        PyObject *k = text(s);
        if (!k) return nullptr;
        PyObject *stored = PyDict_SetDefault(memo, k, k);
        Py_DECREF(k);
        slot = {s, stored};
        return stored;
    }

    PyObject *build(dom::element node, unsigned depth = 0) {
        switch (node.type()) {
            case Kind::STRING: return text(node.get_string().value_unsafe());
            case Kind::INT64: return PyLong_FromLongLong(node.get_int64().value_unsafe());
            case Kind::UINT64: return PyLong_FromUnsignedLongLong(node.get_uint64().value_unsafe());
            case Kind::DOUBLE: return PyFloat_FromDouble(node.get_double().value_unsafe());
            case Kind::BOOL: return PyBool_FromLong(node.get_bool().value_unsafe());
            case Kind::NULL_VALUE: return Py_NewRef(Py_None);
            case Kind::ARRAY:
            case Kind::OBJECT: break;
            default: return nullptr;
        }
        if (depth >= 128 || Py_EnterRecursiveCall(" while decoding JSON")) return nullptr;
        PyObject *out;
        if (node.is_array()) {
            auto rows = node.get_array().value_unsafe();
            out = PyList_New(Py_ssize_t(rows.size()));
            if (out) {
                Py_ssize_t i = 0;
                for (auto item : rows) {
                    PyObject *value = build(item, depth+1);
                    if (!value) { Py_CLEAR(out); break; }
                    PyList_SET_ITEM(out, i++, value);
                }
            }
        } else {
            auto obj = node.get_object().value_unsafe();
            out = obj.size() > 5 ? _PyDict_NewPresized(Py_ssize_t(obj.size())) : PyDict_New();
            if (out) {
                for (auto entry : obj) {
                    PyObject *name = key(entry.key);
                    PyObject *value = name ? build(entry.value, depth+1) : nullptr;
                    int ok = value ? PyDict_SetItem(out, name, value) : -1;
                    Py_XDECREF(value);
                    if (ok < 0) { Py_CLEAR(out); break; }
                }
            }
        }
        Py_LeaveRecursiveCall();
        return out;
    }
};

PyObject *scan(PyObject *original, PyObject *const *args, Py_ssize_t n, PyObject *kwargs) {
    int overflow = 0;
    if (n == 2 && !kwargs && PyUnicode_CheckExact(args[0]) &&
        PyUnicode_GET_LENGTH(args[0]) >= 2048 && PyLong_CheckExact(args[1]) &&
        PyLong_AsLongAndOverflow(args[1], &overflow) == 0 && !overflow && !PyErr_Occurred()) {
        PyObject *value = nullptr;
        if (visit(args[0], [&](dom::element root) {
            Materializer builder;
            if (builder.memo) value = builder.build(root);
            return value != nullptr;
        })) {
            // raw_decode must stop before trailing JSON whitespace.
            Py_ssize_t end = PyUnicode_GET_LENGTH(args[0]);
            while (end && PyUnicode_READ_CHAR(args[0], end-1) <= 32) --end;
            ++metrics.materialized;
            return Py_BuildValue("(Nn)", value, end);
        }
        if (PyErr_ExceptionMatches(PyExc_RecursionError)) PyErr_Clear();
        if (PyErr_Occurred()) return nullptr;
    }
    return PyObject_Vectorcall(original, args, size_t(n), kwargs);
}
} // namespace

extern "C" PyObject *ep_json_scanner(PyObject *, PyObject *original) {
    static PyMethodDef def = {"scan_once", reinterpret_cast<PyCFunction>(scan),
                              METH_FASTCALL | METH_KEYWORDS, nullptr};
    return PyCFunction_New(&def, original);
}
