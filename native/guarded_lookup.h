#ifndef EPONA_GUARDED_LOOKUP_H
#define EPONA_GUARDED_LOOKUP_H

#if EPONA_PY_312

/* All borrowed values live under the GIL. This backend performs only reads and
 * rejects any representation which could call Python during one. */
typedef struct {
    PyObject *name;
    const PyDictKeysObject *shared_keys;
    Py_ssize_t index;
    Py_ssize_t member_offset;
} LookupField;

typedef struct {
    uintptr_t address;
    unsigned int version;
    int allowed;
} LookupResultType;

typedef struct {
    ZaCtxKernel kernel;
    PyTypeObject *receiver_type;
    LookupField cache;
    LookupField direct;
    PyObject *builtins;
    PyObject *class_name;
    PyObject *object_class_descriptor; /* Borrowed from the immutable object type. */
    PyTypeObject *excluded[8]; /* Borrowed from the guarded namespaces. */
    LookupResultType observed_types[4];
    uint64_t globals_version;
    uint64_t builtins_version;
    unsigned int type_version;
    unsigned int result_mask;
    int excluded_count;
    uintptr_t sentinel;
} GuardedLookup;

/* MSVC cannot initialize static pointers from dllimport data symbols. */
#define EPONA_LOOKUP_STATIC_TYPES(X) \
    X(0, PyUnicode_Type) \
    X(1, PyLong_Type) \
    X(2, PyBool_Type) \
    X(3, PyFloat_Type) \
    X(4, PyBytes_Type) \
    X(5, PyTuple_Type) \
    X(6, PyDict_Type) \
    X(7, _PyNone_Type) \
    X(8, PyBaseObject_Type)

static int lookup_is_unicode_dict(PyObject *object) {
    return object && PyDict_CheckExact(object) && DK_IS_UNICODE(((PyDictObject *)object)->ma_keys);
}

static uint64_t lookup_namespace_version(PyObject *dict) {
    /* Registering a dict watcher changes the low bits independently of data. */
    return ((PyDictObject *)dict)->ma_version_tag & ~(uint64_t)DICT_VERSION_MASK;
}

static int lookup_has_shared_values(PyTypeObject *type) {
    const unsigned long flags = Py_TPFLAGS_HEAPTYPE | Py_TPFLAGS_MANAGED_DICT;
    return (type->tp_flags & flags) == flags;
}

static int lookup_safe_mro(PyTypeObject *type) {
    if (!type->tp_mro) return 0;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(type->tp_mro); ++i) {
        PyTypeObject *base = (PyTypeObject *)PyTuple_GET_ITEM(type->tp_mro, i);
        PyObject *dict = PyType_GetDict(base);
        int ok = lookup_is_unicode_dict(dict);
        Py_XDECREF(dict);
        if (!ok) return 0;
    }
    return 1;
}

static inline PyObject *lookup_instance_field(const LookupField *field, PyObject *receiver) {
    if (field->member_offset) {
        return *(PyObject **)((char *)receiver + field->member_offset);
    }
    PyDictOrValues dict_or_values = *_PyObject_DictOrValuesPointer(receiver);
    if (_PyDictOrValues_IsValues(dict_or_values)) {
        const PyDictKeysObject *keys = ((PyHeapTypeObject *)Py_TYPE(receiver))->ht_cached_keys;
        if (keys != field->shared_keys || field->index < 0) return NULL;
        return _PyDictOrValues_GetValues(dict_or_values)->values[field->index];
    }
    PyObject *dict = _PyDictOrValues_GetDict(dict_or_values);
    if (!lookup_is_unicode_dict(dict)) return NULL;
    return PyDict_GetItemWithError(dict, field->name);
}

static int plan_lookup_field(LookupField *field, PyTypeObject *type, PyObject *name) {
    PyObject *attribute = _PyType_Lookup(type, name);
    field->name = name;
    field->index = -1;
    /* Dataclass defaults can also be inert class attributes. Require an
     * instance value on every execution, never substitute the default. */
    if (attribute && attribute != Py_None && !PyBool_Check(attribute) &&
        !PyFloat_CheckExact(attribute) && !PyLong_CheckExact(attribute) &&
        !PyUnicode_CheckExact(attribute)) {
        if (Py_TYPE(attribute) != &PyMemberDescr_Type) return 0;
        const PyMemberDef *member = ((PyMemberDescrObject *)attribute)->d_member;
        if (!PyType_IsSubtype(type, PyDescr_TYPE(attribute)) || member->flags ||
            member->type != T_OBJECT_EX || member->offset <= 0 ||
            member->offset > type->tp_basicsize - (Py_ssize_t)sizeof(void *)) return 0;
        field->member_offset = member->offset;
        return 1;
    }
    if (!lookup_has_shared_values(type)) return 0;
    PyDictKeysObject *keys = ((PyHeapTypeObject *)type)->ht_cached_keys;
    if (keys && DK_IS_UNICODE(keys)) {
        field->shared_keys = keys;
        PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(keys);
        for (Py_ssize_t i = 0; i < keys->dk_nentries; ++i) {
            PyObject *candidate = entries[i].me_key;
            if (candidate && PyUnicode_Compare(candidate, name) == 0) {
                field->index = i;
                break;
            }
        }
    }
    return 1;
}

static inline int lookup_namespaces_valid(const GuardedLookup *plan, PyObject *globals, PyObject *builtins) {
    return !plan->builtins || (plan->builtins == builtins && PyDict_CheckExact(globals) &&
           lookup_namespace_version(globals) == plan->globals_version &&
           lookup_namespace_version(builtins) == plan->builtins_version);
}

/* A general table can contain custom hash/equality callbacks. Bound the scan
 * for None-key reads to very small tables of exact strings and None. */
static inline int read_lookup_dict(PyObject *container, PyObject *key, PyObject **value) {
    if (!container || !PyDict_CheckExact(container)) return 0;
    *value = NULL;
    if (DK_IS_UNICODE(((PyDictObject *)container)->ma_keys)) {
        if (key == Py_None) return 1;
        if (!PyUnicode_CheckExact(key)) return 0;
        *value = PyDict_GetItemWithError(container, key);
        return 1;
    }
    if (key != Py_None || PyDict_GET_SIZE(container) > 8) return 0;
    Py_ssize_t position = 0;
    PyObject *entry_key, *entry_value;
    PyObject *found = NULL;
    while (PyDict_Next(container, &position, &entry_key, &entry_value)) {
        if (entry_key == Py_None) found = entry_value;
        else if (!PyUnicode_CheckExact(entry_key)) return 0;
    }
    *value = found;
    return 1;
}

static EPONA_COLD int refine_lookup_result(GuardedLookup *plan, LookupResultType *slot, PyTypeObject *type) {
    *slot = (LookupResultType){(uintptr_t)type, type->tp_version_tag, 0};
    if (!plan->object_class_descriptor || type->tp_getattro != PyObject_GenericGetAttr ||
        !lookup_safe_mro(type)) return 0;
    PyObject *descriptor = _PyType_Lookup(type, plan->class_name);
    if (descriptor != plan->object_class_descriptor || !type->tp_version_tag) return 0;
    for (int i = 0; i < plan->excluded_count; ++i) {
        if (PyType_IsSubtype(type, plan->excluded[i])) return 0;
    }
    slot->version = type->tp_version_tag;
    slot->allowed = 1;
    return 1;
}

static inline int lookup_result_allowed(GuardedLookup *plan, PyTypeObject *type) {
#define EPONA_MATCH_LOOKUP_TYPE(bit, symbol) \
    if (type == &symbol) return (plan->result_mask & (1u << (bit))) != 0;
    EPONA_LOOKUP_STATIC_TYPES(EPONA_MATCH_LOOKUP_TYPE)
#undef EPONA_MATCH_LOOKUP_TYPE
    for (unsigned int i = 0; i < sizeof(plan->observed_types) / sizeof(plan->observed_types[0]); ++i) {
        LookupResultType *slot = &plan->observed_types[i];
        if (slot->address == (uintptr_t)type) return slot->version == type->tp_version_tag && slot->allowed;
        if (!slot->address) return refine_lookup_result(plan, slot, type);
    }
    return 0;
}

static inline PyObject *lookup_boxed_value(GuardedLookup *plan, PyObject *const *args) {
    if (plan->receiver_type->tp_version_tag != plan->type_version) return NULL;
    PyObject *key = args[1];
    if (plan->sentinel) {
        PyObject *cache = lookup_instance_field(&plan->cache, args[0]);
        PyObject *cached;
        if (!read_lookup_dict(cache, key, &cached)) return NULL;
        if (cached && (uintptr_t)cached != plan->sentinel) return Py_NewRef(cached);
        if (!plan->direct.name || PyErr_Occurred()) return NULL;
    }
    PyObject *container = lookup_instance_field(&plan->direct, args[0]);
    PyObject *value = NULL;
    if (!read_lookup_dict(container, key, &value)) {
        if (!container || !PyTuple_CheckExact(container) || !PyLong_CheckExact(key) ||
            !_PyLong_IsCompact((PyLongObject *)key)) return NULL;
        Py_ssize_t index = _PyLong_CompactValue((PyLongObject *)key);
        Py_ssize_t size = PyTuple_GET_SIZE(container);
        if (index < 0) index += size;
        if (index >= 0 && index < size) value = PyTuple_GET_ITEM(container, index);
    }
    if (!value) return NULL;
    return !plan->excluded_count || lookup_result_allowed(plan, Py_TYPE(value)) ? Py_NewRef(value) : NULL;
}

static PyObject *run_guarded_lookup(const void *context, PyObject *const *args, Py_ssize_t nargs,
                                    PyObject *globals, int *guard_failed) {
    GuardedLookup *plan = (GuardedLookup *)context;
    if (nargs == 2 && Py_TYPE(args[0]) == plan->receiver_type &&
        lookup_namespaces_valid(plan, globals, plan->builtins)) {
        PyObject *value = lookup_boxed_value(plan, args);
        if (value) return value;
    }
    /* Replay with the original frame if an exact built-in lookup failed. */
    PyErr_Clear();
    *guard_failed = 1;
    return NULL;
}

static void free_guarded_lookup(PyObject *capsule) {
    GuardedLookup *plan = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!plan) return;
    Py_DECREF(plan->receiver_type);
    Py_XDECREF(plan->cache.name);
    Py_XDECREF(plan->direct.name);
    Py_XDECREF(plan->builtins);
    Py_XDECREF(plan->class_name);
    PyMem_Free(plan);
}

static PyObject *py_guarded_lookup_candidate(PyObject *self, PyObject *code) {
    (void)self;
    return PyBool_FromLong(PyCode_Check(code) && epona_object_lookup_candidate((PyCodeObject *)code));
}

static PyObject *lookup_binding(PyObject *globals, PyObject *builtins, PyObject *name) {
    PyObject *value = PyDict_GetItemWithError(globals, name);
    if (value || PyErr_Occurred()) return value;
    return PyDict_GetItemWithError(builtins, name);
}

static PyObject *py_guarded_lookup_kernel(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *receiver, *cache_field, *direct_field, *globals, *builtins, *class_names, *sentinel_name;
    if (!PyArg_ParseTuple(args, "OOOOOOO", &receiver, &cache_field, &direct_field, &globals,
                          &builtins, &class_names, &sentinel_name)) return NULL;
    if ((cache_field == Py_None && direct_field == Py_None) ||
        (cache_field != Py_None && !PyUnicode_CheckExact(cache_field)) ||
        (direct_field != Py_None && !PyUnicode_CheckExact(direct_field)) ||
        (cache_field == Py_None) != (sentinel_name == Py_None) ||
        !PyTuple_CheckExact(class_names) || PyTuple_GET_SIZE(class_names) > 8 ||
        !lookup_is_unicode_dict(globals) || !lookup_is_unicode_dict(builtins)) Py_RETURN_NONE;

    PyTypeObject *type = Py_TYPE(receiver);
    if (type->tp_getattro != PyObject_GenericGetAttr || !lookup_safe_mro(type)) Py_RETURN_NONE;
    GuardedLookup plan = {0};
    if ((cache_field != Py_None && !plan_lookup_field(&plan.cache, type, cache_field)) ||
        (direct_field != Py_None && !plan_lookup_field(&plan.direct, type, direct_field)) ||
        !type->tp_version_tag) Py_RETURN_NONE;
    plan.type_version = type->tp_version_tag;

    Py_ssize_t count = PyTuple_GET_SIZE(class_names);
    if (count) {
        if (!plan.direct.name) Py_RETURN_NONE;
        plan.excluded_count = (int)count;
        PyObject *isinstance_name = PyUnicode_InternFromString("isinstance");
        if (!isinstance_name) return NULL;
        PyObject *isinstance_fn = lookup_binding(globals, builtins, isinstance_name);
        Py_DECREF(isinstance_name);
        if (PyErr_Occurred()) return NULL;
        PyObject *modules = PyImport_GetModuleDict();
        if (!lookup_is_unicode_dict(modules)) Py_RETURN_NONE;
        PyObject *builtin_module = PyDict_GetItemString(modules, "builtins");
        if (!isinstance_fn || Py_TYPE(isinstance_fn) != &PyCFunction_Type ||
            !builtin_module || PyCFunction_GET_SELF(isinstance_fn) != builtin_module ||
            strcmp(((PyCFunctionObject *)isinstance_fn)->m_ml->ml_name, "isinstance") != 0) Py_RETURN_NONE;

        for (Py_ssize_t i = 0; i < count; ++i) {
            PyObject *name = PyTuple_GET_ITEM(class_names, i);
            if (!PyUnicode_CheckExact(name)) Py_RETURN_NONE;
            PyObject *test = lookup_binding(globals, builtins, name);
            if (PyErr_Occurred()) return NULL;
            if (!test || Py_TYPE(test) != &PyType_Type) Py_RETURN_NONE;
            plan.excluded[i] = (PyTypeObject *)test;
        }
#define EPONA_LOOKUP_TYPE_ADDRESS(bit, symbol) &symbol,
        PyTypeObject *const lookup_result_types[] = {
            EPONA_LOOKUP_STATIC_TYPES(EPONA_LOOKUP_TYPE_ADDRESS)
        };
#undef EPONA_LOOKUP_TYPE_ADDRESS
        for (unsigned int i = 0; i < sizeof(lookup_result_types) / sizeof(lookup_result_types[0]); ++i) {
            int allowed = 1;
            for (Py_ssize_t j = 0; j < count; ++j) {
                if (PyType_IsSubtype(lookup_result_types[i], plan.excluded[j])) {
                    allowed = 0;
                    break;
                }
            }
            if (allowed) plan.result_mask |= 1u << i;
        }
        if (!plan.result_mask) Py_RETURN_NONE;
    }
    if (sentinel_name != Py_None) {
        if (!PyUnicode_CheckExact(sentinel_name)) Py_RETURN_NONE;
        PyObject *sentinel = lookup_binding(globals, builtins, sentinel_name);
        if (PyErr_Occurred()) return NULL;
        if (!sentinel) Py_RETURN_NONE;
        plan.sentinel = (uintptr_t)sentinel;
    }
    if (count || plan.sentinel) {
        plan.builtins = builtins;
        plan.globals_version = lookup_namespace_version(globals);
        plan.builtins_version = lookup_namespace_version(builtins);
    }

    GuardedLookup *owned = PyMem_Malloc(sizeof(*owned));
    if (!owned) return PyErr_NoMemory();
    *owned = plan;
    owned->receiver_type = (PyTypeObject *)Py_NewRef(type);
    owned->cache.name = Py_XNewRef(plan.cache.name);
    owned->direct.name = Py_XNewRef(plan.direct.name);
    owned->builtins = Py_XNewRef(plan.builtins);
    if (count) {
        owned->class_name = PyUnicode_InternFromString("__class__");
        if (owned->class_name) {
            PyObject *base_dict = PyType_GetDict(&PyBaseObject_Type);
            if (base_dict) {
                owned->object_class_descriptor = PyDict_GetItemWithError(base_dict, owned->class_name);
                Py_DECREF(base_dict);
            }
        }
    }
    owned->kernel = (ZaCtxKernel){run_guarded_lookup, owned};
    PyObject *capsule = PyErr_Occurred() ? NULL :
                        PyCapsule_New(owned, "epona.ctx_native_fn", free_guarded_lookup);
    if (!capsule) {
        Py_DECREF(owned->receiver_type);
        Py_XDECREF(owned->cache.name);
        Py_XDECREF(owned->direct.name);
        Py_XDECREF(owned->builtins);
        Py_XDECREF(owned->class_name);
        PyMem_Free(owned);
    }
    return capsule;
}

#undef EPONA_LOOKUP_STATIC_TYPES
#endif
#endif
