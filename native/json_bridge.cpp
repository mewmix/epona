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
