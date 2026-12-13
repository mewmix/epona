#include "json_bridge.h"
#include "vendor/simdjson/simdjson.h"
#include <cstring>
#include <memory>
#include <new>
#include <type_traits>

namespace {
namespace dom = simdjson::dom;
using Kind = dom::element_type;
constexpr size_t limit = EP_JSON_MAX;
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
        else if (parser.allocate(size_t(n), 128)) return false; // bound ignored subtrees too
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
template<bool KnownHash>
struct Materializer {
    struct Slot {
        std::string_view bytes;
        PyObject *key = nullptr;
    };
    struct HashedSlot : Slot {
        Py_hash_t hash = 0;
    };
    using CacheSlot = std::conditional_t<KnownHash, HashedSlot, Slot>;
    CacheSlot cache[128]{};
    PyObject *memo = PyDict_New();
    ~Materializer() { Py_XDECREF(memo); }

    static PyObject *text(std::string_view s) {
        return PyUnicode_DecodeUTF8(s.data(), Py_ssize_t(s.size()), nullptr);
    }

    PyObject *key(std::string_view s, Py_hash_t &hash) {
        size_t i = s.empty() ? 0 : s.size()*17 + uint8_t(s.front())*7 + uint8_t(s.back());
        CacheSlot &slot = cache[i % 128];
        if (slot.key && slot.bytes == s) {
            if constexpr (KnownHash) hash = slot.hash;
            return slot.key;
        }
        PyObject *k = text(s);
        if (!k) return nullptr;
        PyObject *stored = PyDict_SetDefault(memo, k, k);
        Py_DECREF(k);
        if (!stored) return nullptr;
        if constexpr (KnownHash) {
            hash = PyObject_Hash(stored);
            if (hash == -1) return nullptr;
            slot.hash = hash;
        }
        slot.bytes = s;
        slot.key = stored;
        return stored;
    }

    static int insert(PyObject *out, PyObject *name, PyObject *value, Py_hash_t hash) {
#if PY_VERSION_HEX >= 0x030C0000 && PY_VERSION_HEX < 0x030D0000
        // Experiment only on the version whose exported private API is
        // qualified by the benchmark. The installed scanner uses the
        // public API. Keys are exact Unicode owned by the document memo.
        if constexpr (KnownHash) return _PyDict_SetItem_KnownHash(out, name, value, hash);
#endif
        (void)hash;
        return PyDict_SetItem(out, name, value);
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
                    Py_hash_t hash = 0;
                    PyObject *name = key(entry.key, hash);
                    // Save the hash in a local before descending: recursion
                    // may replace the same front-cache slot.
                    PyObject *value = name ? build(entry.value, depth+1) : nullptr;
                    int ok = value ? insert(out, name, value, hash) : -1;
                    Py_XDECREF(value);
                    if (ok < 0) { Py_CLEAR(out); break; }
                }
            }
        }
        Py_LeaveRecursiveCall();
        return out;
    }
};

template<bool KnownHash>
PyObject *scan(PyObject *original, PyObject *const *args, Py_ssize_t n, PyObject *kwargs) {
    int overflow = 0;
    if (n == 2 && !kwargs && PyUnicode_CheckExact(args[0]) &&
        PyUnicode_GET_LENGTH(args[0]) >= EP_JSON_MIN && PyLong_CheckExact(args[1]) &&
        PyLong_AsLongAndOverflow(args[1], &overflow) == 0 && !overflow && !PyErr_Occurred()) {
        PyObject *value = nullptr;
        if (visit(args[0], [&](dom::element root) {
            Materializer<KnownHash> builder;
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
    static PyMethodDef def = {"scan_once", reinterpret_cast<PyCFunction>(scan<false>),
                              METH_FASTCALL | METH_KEYWORDS, nullptr};
    return PyCFunction_New(&def, original);
}

#if PY_VERSION_HEX >= 0x030C0000 && PY_VERSION_HEX < 0x030D0000
extern "C" PyObject *ep_json_scanner_known_hash(PyObject *, PyObject *original) {
    static PyMethodDef def = {"scan_once", reinterpret_cast<PyCFunction>(scan<true>),
                              METH_FASTCALL | METH_KEYWORDS, nullptr};
    return PyCFunction_New(&def, original);
}
#endif

#include <unordered_map>
namespace {
bool as_view(PyObject *value, std::string_view &out) {
    if (!PyUnicode_CheckExact(value) || PyUnicode_GET_LENGTH(value)>256) return false;
    Py_ssize_t n;
    const char *p = PyUnicode_AsUTF8AndSize(value, &n);
    if (!p) {
        if (PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) PyErr_Clear();
        return false;
    }
    out = {p, size_t(n)};
    return true;
}

bool integer(PyObject *o, int64_t &value) {
    if (!PyLong_CheckExact(o)) return false;
    int overflow;
    value = PyLong_AsLongLongAndOverflow(o, &overflow);
    return !overflow && !PyErr_Occurred();
}

PyObject *at(PyObject *tuple, int64_t i) {
    if (!tuple || !PyTuple_CheckExact(tuple) || i<0 || i>=PyTuple_GET_SIZE(tuple)) return nullptr;
    return PyTuple_GET_ITEM(tuple, i);
}

// Read only the Tier 2 list -> required field(s) -> leaf subset.
struct Path {
    std::string_view names[2];
    unsigned count = 0;
    bool read(PyObject *arena, PyObject *root, int leaf) {
        PyObject *nodes = at(arena,0), *fields = at(arena,1);
        int64_t i, k;
        if (!root || !integer(root,i)) return false;
        for (unsigned level=0; level<=3; ++level) {
            PyObject *node = at(nodes,i);
            if (!at(node,7) || !integer(at(node,0),k)) return false;
            if (level && k == leaf) return count != 0;
            if (!integer(at(node,6),i)) return false;
            if (!level) {
                if (k != 7) return false; // NODE_LIST
                continue;
            }
            int64_t width;
            if (k!=10 || count==2 || !integer(at(node,7),width) || width!=1) return false;
            PyObject *field = at(fields,i);
            if (at(field,2) != Py_True || !integer(at(field,1),i) ||
                !as_view(at(field,0),names[count])) return false;
            ++count;
        }
        return false;
    }

    bool get(dom::element row, dom::element &value) const {
        for (unsigned j=0; j<count; ++j) {
            if (!row.is_object()) return false;
            bool found = false;
            // Last occurrence wins, including escaped equivalent names.
            // Copy the handle before the temporary simdjson_result expires.
            const auto object = row.get_object().value_unsafe();
            for (auto field : object) {
                if (field.key == names[j]) {
                    value = field.value;
                    found = true;
                }
            }
            if (!found) return false;
            row = value;
        }
        return true;
    }
};

template<class T> using Groups = std::unordered_map<T, int64_t>;
struct Index {
    Groups<int64_t> numbers;
    Groups<std::string_view> names;
    bool strings = false;
    bool insert(PyObject *query, int64_t &id) {
        if (strings) {
            std::string_view s;
            if (!as_view(query,s)) return false;
            id = names.emplace(s,int64_t(names.size()+1)).first->second;
        } else {
            int64_t n;
            if (!integer(query,n)) return false;
            id = numbers.emplace(n,int64_t(numbers.size()+1)).first->second;
        }
        return true;
    }
    bool lookup(dom::element key, int64_t &id) const {
        if (strings) {
            if (!key.is_string()) return false;
            auto it = names.find(key.get_string().value_unsafe());
            id = it == names.end() ? 0 : it->second;
        } else {
            int64_t n;
            if (key.get_int64().get(n)) return false;
            auto it = numbers.find(n);
            id = it == numbers.end() ? 0 : it->second;
        }
        return true;
    }
};

bool project(dom::element root, bool stream, PyObject *arena, PyObject *queries, int op, int flags,
             EponaAggregate *a) {
    const bool grouped = op == AG_GROUP;
    const bool scalar = flags == AG_SCALAR;
    if (!root.is_array() || !at(arena,3) ||
        !(grouped ? flags==AG_PAIRS : op==AG_QUADRATIC && (flags==0 || scalar))) return false;
    Path value, select;
    if (!value.read(arena,at(arena,2),1)) return false;
    if (grouped || at(arena,3)!=Py_None) {
        if (!select.read(arena,at(arena,3), grouped ? 0 : 3)) return false;
    }
    if (!PyTuple_CheckExact(queries) && !PyList_CheckExact(queries)) return false;
    const auto rows = root.get_array().value_unsafe();
    size_t n = rows.size();
    size_t m = scalar ? 1 : size_t(Py_SIZE(queries));
    if (!n || !m || m > 4096 || n+m > 262144) return false;
    constexpr size_t tile = 512;
    a->streaming = !grouped && stream && a->fold && n>tile;
    size_t capacity = a->streaming ? tile : n;
    a->keys = static_cast<int64_t *>(PyMem_Malloc((capacity+m)*(grouped ? 2 : 1)*sizeof(int64_t)));
    if (!a->keys) return false;
    a->m = m;
    a->values = a->keys + (grouped ? n : 0);
    a->queries = a->values+capacity;
    a->upper = grouped ? a->queries+m : a->queries;
    Index index;
    for (size_t j=0; j<m; ++j) {
        if (scalar) { a->queries[j] = 0; break; }
        PyObject *q = PyList_CheckExact(queries) ? PyList_GET_ITEM(queries,j) : PyTuple_GET_ITEM(queries,j);
        if (grouped) {
            if (!j) index.strings = PyUnicode_CheckExact(q);
            if (!index.insert(q,a->queries[j])) return false;
            a->upper[j] = 0;
        } else if (!integer(q,a->queries[j])) return false;
    }
    a->groups = index.names.size() + index.numbers.size() + 1;
    a->n = 0;
    size_t used = 0;
    for (auto row : rows) {
        dom::element item;
        if (select.count) {
            if (!select.get(row,item)) return false;
            if (grouped) {
                if (!index.lookup(item,a->keys[a->n])) return false;
                if (!a->keys[a->n]) continue;
            } else {
                if (!item.is_bool()) return false;
                if (!item.get_bool().value_unsafe()) continue;
            }
        }
        if (!value.get(row,item) || item.get_int64().get(a->values[used])) return false;
        ++a->n;
        ++used;
        if (a->streaming && used == tile) {
            a->fold(a, used);
            used = 0;
        }
    }
    if (a->streaming && used) a->fold(a,used);
    return true;
}

// module_core owns and frees the allocation even on a late proof failure.
int prepare_json(PyObject *packed, PyObject *queries, PyObject *weights,
                 int op, int flags, EponaAggregate *a) {
    if (weights || !at(packed,1)) return 0;
    bool ok = visit(at(packed,0), [&](dom::element root) {
        return project(root,at(packed,2)==Py_True,at(packed,1),queries,op,flags,a);
    });
    if (ok) ++metrics.projected;
    return ok;
}
} // namespace

extern "C" PyObject *ep_json_provider(PyObject *, PyObject *) {
    static EponaAggregateProvider provider = {prepare_json};
    return PyCapsule_New(&provider, EPONA_AGGREGATE_PROVIDER, nullptr);
}
