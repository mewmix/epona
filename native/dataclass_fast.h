#ifndef EPONA_DATACLASS_FAST_H
#define EPONA_DATACLASS_FAST_H

#if EPONA_PY_312

#define DC_MAX_FIELDS 64
#define DC_PLAN_CACHE_SIZE 16

typedef struct {
    PyObject *name;                 /* Strong ref to exact str field name */
    PyObject *class_default;        /* Borrowed inert class default (alive while tp_version valid) */
    Py_ssize_t member_offset;       /* >0 if slotted T_OBJECT_EX member */
    Py_ssize_t shared_index;        /* >=0 if in ht_cached_keys */
    uint8_t is_slot;
} DcFieldPlan;

typedef struct {
    PyTypeObject *tp;               /* Borrowed; NEVER dereferenced unless == live Py_TYPE(obj) */
    unsigned int tp_version;        /* Must be != 0 and match tp->tp_version_tag */
    PyObject *fields_dict;          /* Borrowed from tp.__dict__; valid only while tp_version matches */
    uint64_t fields_version;        /* ma_version_tag of fields_dict */
    const PyDictKeysObject *shared_keys;
    uint8_t has_shared_values;
    uint8_t all_slotted;            /* 1 if every field is a slot and class has no __dict__ */
    int nfields;
    DcFieldPlan fields[DC_MAX_FIELDS];
} DcTypePlan;

typedef struct {
    int active;
    PyFunctionObject *asdict_fn;    /* Strong ref to dataclasses.asdict */
    PyObject *expected_code;
    PyObject *inner_code;
    PyObject *dc_globals;           /* Strong ref to dataclasses.__dict__ */
    PyObject *dc_builtins;          /* Strong ref to builtins.__dict__ */
    PyObject *orig_asdict_inner;    /* Strong ref to original dataclasses._asdict_inner */
    PyObject *field_type;           /* Strong ref to dataclasses.Field */
    PyObject *field_marker;         /* Strong ref to dataclasses._FIELD */
    PyObject *s_dataclass_fields;   /* Strong ref to "__dataclass_fields__" */
    PyObject *s_dict_factory;       /* Strong ref to "dict_factory" */
    PyObject *s_field_type;         /* Strong ref to "_field_type" */
    PyObject *s_name;               /* Strong ref to "name" */
    vectorcallfunc orig_vc;
    uint64_t dc_globals_ver;
    uint64_t dc_builtins_ver;
    uint64_t hits;
    uint64_t fallbacks;
    int plan_count;
    DcTypePlan plans[DC_PLAN_CACHE_SIZE];
} DcAsdictCtx;

static DcAsdictCtx g_dc_ctx = {0};

static void dc_plan_clear(DcTypePlan *p) {
    for (int i = 0; i < p->nfields; i++) {
        Py_CLEAR(p->fields[i].name);
    }
    memset(p, 0, sizeof(*p));
}

static void dc_clear_all_plans(void) {
    for (int i = 0; i < g_dc_ctx.plan_count; i++) {
        dc_plan_clear(&g_dc_ctx.plans[i]);
    }
    g_dc_ctx.plan_count = 0;
}

static void dc_uninstall_internal(void) {
    if (g_dc_ctx.asdict_fn != NULL) {
        if (g_dc_ctx.asdict_fn->vectorcall != g_dc_ctx.orig_vc && g_dc_ctx.orig_vc != NULL) {
            g_dc_ctx.asdict_fn->func_version = 0;
            PyFunction_SetVectorcall(g_dc_ctx.asdict_fn, g_dc_ctx.orig_vc);
        }
    }
    g_dc_ctx.active = 0;
    dc_clear_all_plans();
    Py_CLEAR(g_dc_ctx.asdict_fn);
    Py_CLEAR(g_dc_ctx.dc_globals);
    Py_CLEAR(g_dc_ctx.dc_builtins);
    Py_CLEAR(g_dc_ctx.orig_asdict_inner);
    Py_CLEAR(g_dc_ctx.field_type);
    Py_CLEAR(g_dc_ctx.field_marker);
    Py_CLEAR(g_dc_ctx.s_dataclass_fields);
    Py_CLEAR(g_dc_ctx.s_dict_factory);
    Py_CLEAR(g_dc_ctx.s_field_type);
    Py_CLEAR(g_dc_ctx.s_name);
    Py_CLEAR(g_dc_ctx.expected_code);
    Py_CLEAR(g_dc_ctx.inner_code);
    g_dc_ctx.orig_vc = NULL;
    g_dc_ctx.dc_globals_ver = 0;
    g_dc_ctx.dc_builtins_ver = 0;
}

static inline int dc_is_atomic(PyObject *v) {
    PyTypeObject *tp = Py_TYPE(v);
    if (tp == &PyUnicode_Type || tp == &PyLong_Type || tp == &PyFloat_Type ||
        tp == &PyBool_Type || v == Py_None || tp == &PyBytes_Type ||
        tp == &PyComplex_Type || tp == &PyRange_Type) {
        return 1;
    }
    if (v == Py_NotImplemented || v == Py_Ellipsis ||
        tp == &PyType_Type || tp == &PyFunction_Type ||
        tp == &PyCFunction_Type || tp == &PyCode_Type ||
        tp == &PyProperty_Type) {
        return 1;
    }
    return 0;
}

static int dc_build_plan(DcTypePlan *dst, PyTypeObject *tp) {
    if (!tp || Py_TYPE(tp) != &PyType_Type) return 0;
    if (tp->tp_getattro != PyObject_GenericGetAttr) return 0;
    if (!lookup_safe_mro(tp)) return 0;

    PyObject *fields_dict = _PyType_Lookup(tp, g_dc_ctx.s_dataclass_fields);
    if (!fields_dict || !PyDict_CheckExact(fields_dict)) return 0;
    if (!tp->tp_version_tag) return 0;

    int has_shared = lookup_has_shared_values(tp);
    PyDictKeysObject *cached_keys = NULL;
    if (has_shared) {
        cached_keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
        if (cached_keys && DK_IS_UNICODE(cached_keys)) {
            /* Ensure __dataclass_fields__ is not in shared instance keys. */
            PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(cached_keys);
            for (Py_ssize_t k = 0; k < cached_keys->dk_nentries; k++) {
                PyObject *cand = entries[k].me_key;
                if (cand && PyUnicode_Compare(cand, g_dc_ctx.s_dataclass_fields) == 0) {
                    return 0;
                }
            }
        } else {
            cached_keys = NULL;
        }
    }

    /* Check if __dataclass_fields__ itself could be a slot on instances. */
    if (Py_TYPE(fields_dict) == &PyMemberDescr_Type) return 0;

    DcTypePlan tmp;
    memset(&tmp, 0, sizeof(tmp));
    tmp.tp = tp;
    tmp.tp_version = tp->tp_version_tag;
    tmp.fields_dict = fields_dict;
    tmp.fields_version = ((PyDictObject *)fields_dict)->ma_version_tag;
    tmp.shared_keys = cached_keys;
    tmp.has_shared_values = (uint8_t)(has_shared != 0);
    tmp.all_slotted = (uint8_t)(!has_shared && tp->tp_dictoffset == 0);

    Py_ssize_t pos = 0;
    PyObject *fkey = NULL;
    PyObject *fval = NULL;
    int nfields = 0;

    while (PyDict_Next(fields_dict, &pos, &fkey, &fval)) {
        if ((PyObject *)Py_TYPE(fval) != g_dc_ctx.field_type) {
            goto fail;
        }
        PyObject *ft = PyObject_GetAttr(fval, g_dc_ctx.s_field_type);
        if (!ft) {
            PyErr_Clear();
            goto fail;
        }
        int is_real_field = (ft == g_dc_ctx.field_marker);
        Py_DECREF(ft);
        if (!is_real_field) continue;

        if (nfields >= DC_MAX_FIELDS) goto fail;

        PyObject *fname = PyObject_GetAttr(fval, g_dc_ctx.s_name);
        if (!fname) {
            PyErr_Clear();
            goto fail;
        }
        if (!PyUnicode_CheckExact(fname)) {
            Py_DECREF(fname);
            goto fail;
        }
        PyObject *attr = _PyType_Lookup(tp, fname);
        DcFieldPlan *fp = &tmp.fields[nfields];
        fp->name = fname; /* Steal ref */
        fp->class_default = NULL;
        fp->member_offset = 0;
        fp->shared_index = -1;
        fp->is_slot = 0;
        nfields++;

        if (attr != NULL) {
            if (Py_TYPE(attr) == &PyMemberDescr_Type) {
                const PyMemberDef *member = ((PyMemberDescrObject *)attr)->d_member;
                if (!PyType_IsSubtype(tp, PyDescr_TYPE(attr)) || member->flags ||
                    member->type != T_OBJECT_EX || member->offset <= 0 ||
                    member->offset > tp->tp_basicsize - (Py_ssize_t)sizeof(void *)) {
                    goto fail;
                }
                fp->is_slot = 1;
                fp->member_offset = member->offset;
            } else {
                /* Reject any descriptor (property, custom __get__/__set__, method, etc.). */
                PyTypeObject *atp = Py_TYPE(attr);
                if (atp->tp_descr_get != NULL || atp->tp_descr_set != NULL) {
                    goto fail;
                }
                /* Inert class default value (e.g. x: int = 0). */
                fp->class_default = attr;
                tmp.all_slotted = 0;
            }
        } else {
            tmp.all_slotted = 0;
        }

        if (!fp->is_slot) {
            if (!has_shared && tp->tp_dictoffset == 0) {
                /* Non-slotted field without an instance dict: only valid if class_default exists,
                 * but fall back conservatively if unusual layout. */
                if (!fp->class_default) goto fail;
            }
            if (cached_keys != NULL) {
                PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(cached_keys);
                for (Py_ssize_t k = 0; k < cached_keys->dk_nentries; k++) {
                    PyObject *cand = entries[k].me_key;
                    if (cand && PyUnicode_Compare(cand, fname) == 0) {
                        fp->shared_index = k;
                        break;
                    }
                }
            }
        }
    }

    /* Re-verify version tags didn't change while building plan. */
    if (tp->tp_version_tag != tmp.tp_version ||
        ((PyDictObject *)fields_dict)->ma_version_tag != tmp.fields_version) {
        goto fail;
    }

    tmp.nfields = nfields;
    dc_plan_clear(dst);
    *dst = tmp;
    return 1;

fail:
    for (int i = 0; i < nfields; i++) {
        Py_CLEAR(tmp.fields[i].name);
    }
    return 0;
}

static DcTypePlan *dc_get_plan(PyTypeObject *tp) {
    unsigned int ver = tp->tp_version_tag;
    if (EPONA_LIKELY(ver != 0)) {
        for (int i = 0; i < g_dc_ctx.plan_count; i++) {
            DcTypePlan *p = &g_dc_ctx.plans[i];
            if (p->tp == tp && p->tp_version == ver) {
                /* Safe to dereference p->fields_dict because tp is live and unmodified. */
                if (EPONA_LIKELY(((PyDictObject *)p->fields_dict)->ma_version_tag == p->fields_version)) {
                    if (i > 0) {
                        DcTypePlan hit = *p;
                        memmove(&g_dc_ctx.plans[1], &g_dc_ctx.plans[0], (size_t)i * sizeof(DcTypePlan));
                        g_dc_ctx.plans[0] = hit;
                        return &g_dc_ctx.plans[0];
                    }
                    return p;
                }
                /* fields_dict mutated in place: rebuild in slot i. */
                if (dc_build_plan(p, tp)) return p;
                dc_plan_clear(p);
                if (i < g_dc_ctx.plan_count - 1) {
                    memmove(&g_dc_ctx.plans[i], &g_dc_ctx.plans[i + 1],
                            (size_t)(g_dc_ctx.plan_count - 1 - i) * sizeof(DcTypePlan));
                    memset(&g_dc_ctx.plans[g_dc_ctx.plan_count - 1], 0, sizeof(DcTypePlan));
                }
                g_dc_ctx.plan_count--;
                return NULL;
            }
        }
    }

    /* Cache miss: evict LRU or insert at end, then move to front. */
    int slot = g_dc_ctx.plan_count;
    if (slot >= DC_PLAN_CACHE_SIZE) {
        slot = DC_PLAN_CACHE_SIZE - 1;
    }
    if (!dc_build_plan(&g_dc_ctx.plans[slot], tp)) {
        return NULL;
    }
    if (slot == g_dc_ctx.plan_count) {
        g_dc_ctx.plan_count++;
    }
    if (slot > 0) {
        DcTypePlan built = g_dc_ctx.plans[slot];
        memmove(&g_dc_ctx.plans[1], &g_dc_ctx.plans[0], (size_t)slot * sizeof(DcTypePlan));
        g_dc_ctx.plans[0] = built;
        return &g_dc_ctx.plans[0];
    }
    return &g_dc_ctx.plans[0];
}

/* Read all nfields borrowed pointers from obj into out_vals[] in pure C (zero Python calls).
 * Returns 1 on success, 0 if fallback is required (missing attribute, shadowed __dataclass_fields__, etc.). */
static inline int dc_read_fields(const DcTypePlan *plan, PyObject *obj, PyObject **out_vals) {
    int n = plan->nfields;
    if (plan->all_slotted) {
        for (int i = 0; i < n; i++) {
            PyObject *v = *(PyObject **)((char *)obj + plan->fields[i].member_offset);
            if (EPONA_UNLIKELY(v == NULL)) return 0;
            out_vals[i] = v;
        }
        return 1;
    }

    PyDictValues *shared_vals = NULL;
    PyObject *inst_dict = NULL;

    if (plan->has_shared_values) {
        PyDictOrValues dov = *_PyObject_DictOrValuesPointer(obj);
        if (_PyDictOrValues_IsValues(dov)) {
            if (EPONA_UNLIKELY(((PyHeapTypeObject *)Py_TYPE(obj))->ht_cached_keys != plan->shared_keys)) {
                return 0;
            }
            shared_vals = _PyDictOrValues_GetValues(dov);
        } else {
            inst_dict = _PyDictOrValues_GetDict(dov);
            if (inst_dict != NULL) {
                if (EPONA_UNLIKELY(!lookup_is_unicode_dict(inst_dict))) return 0;
                if (EPONA_UNLIKELY(PyDict_GetItemWithError(inst_dict, g_dc_ctx.s_dataclass_fields) != NULL)) {
                    return 0;
                }
                if (EPONA_UNLIKELY(PyErr_Occurred())) {
                    PyErr_Clear();
                    return 0;
                }
            }
        }
    } else if (Py_TYPE(obj)->tp_dictoffset != 0) {
        PyObject **dictptr = _PyObject_GetDictPtr(obj);
        inst_dict = dictptr ? *dictptr : NULL;
        if (inst_dict != NULL) {
            if (EPONA_UNLIKELY(!lookup_is_unicode_dict(inst_dict))) return 0;
            if (EPONA_UNLIKELY(PyDict_GetItemWithError(inst_dict, g_dc_ctx.s_dataclass_fields) != NULL)) {
                return 0;
            }
            if (EPONA_UNLIKELY(PyErr_Occurred())) {
                PyErr_Clear();
                return 0;
            }
        }
    }

    for (int i = 0; i < n; i++) {
        const DcFieldPlan *f = &plan->fields[i];
        PyObject *v = NULL;
        if (f->is_slot) {
            v = *(PyObject **)((char *)obj + f->member_offset);
            if (EPONA_UNLIKELY(v == NULL)) return 0;
        } else if (shared_vals != NULL) {
            if (EPONA_LIKELY(f->shared_index >= 0)) {
                v = shared_vals->values[f->shared_index];
            }
            if (v == NULL) {
                v = f->class_default;
                if (EPONA_UNLIKELY(v == NULL)) return 0;
            }
        } else {
            if (inst_dict != NULL) {
                v = PyDict_GetItemWithError(inst_dict, f->name);
                if (v == NULL && PyErr_Occurred()) {
                    PyErr_Clear();
                    return 0;
                }
            }
            if (v == NULL) {
                v = f->class_default;
                if (EPONA_UNLIKELY(v == NULL)) return 0;
            }
        }
        out_vals[i] = v;
    }
    return 1;
}

/* Only the atomic prefix is safe to snapshot. deepcopy, a nested factory
 * or a descriptor can mutate any later field or uninstall the runtime.
 * Pin the names before allocating and read the suffix in Python order. */
static PyObject *dc_convert_instance_plan(const DcTypePlan *plan, PyObject *obj,
                                          PyObject *dict_factory, PyObject *orig_inner) {
    PyObject *values[DC_MAX_FIELDS], *names[DC_MAX_FIELDS];
    int n = plan->nfields, prefix = 0;
    if (!dc_read_fields(plan, obj, values)) return &g_fallback_marker;
    for (int i = 0; i < n; i++)
        names[i] = Py_NewRef(plan->fields[i].name);
    while (prefix < n && dc_is_atomic(values[prefix])) {
        Py_INCREF(values[prefix]);
        prefix++;
    }

    int as_dict = dict_factory == (PyObject *)&PyDict_Type;
    PyObject *out = as_dict ? _PyDict_NewPresized(n) : PyList_New(n);
    if (!out) goto done;
    for (int i = 0; i < n; i++) {
        PyObject *converted;
        if (i < prefix) {
            converted = Py_NewRef(values[i]);
        } else {
            PyObject *value = PyObject_GetAttr(obj, names[i]);
            if (!value) goto error;
            converted = PyObject_CallFunctionObjArgs(orig_inner, value, dict_factory, NULL);
            Py_DECREF(value);
            if (!converted) goto error;
        }
        if (as_dict) {
            int rc = PyDict_SetItem(out, names[i], converted);
            Py_DECREF(converted);
            if (rc < 0) goto error;
        } else {
            PyObject *pair = PyTuple_Pack(2, names[i], converted);
            Py_DECREF(converted);
            if (!pair) goto error;
            PyList_SET_ITEM(out, i, pair);
        }
    }
    if (!as_dict) {
        PyObject *pairs = out;
        out = PyObject_CallOneArg(dict_factory, pairs);
        Py_DECREF(pairs);
    }
    goto done;
error:
    Py_CLEAR(out);
done:
    for (int i = 0; i < prefix; i++) Py_DECREF(values[i]);
    for (int i = 0; i < n; i++) Py_DECREF(names[i]);
    return out;
}

static PyObject *dc_asdict_vectorcall(
    PyObject *func_obj,
    PyObject *const *args,
    size_t nargsf,
    PyObject *kwnames
) {
    PyFunctionObject *func = (PyFunctionObject *)func_obj;
    vectorcallfunc orig_vc = g_dc_ctx.orig_vc ? g_dc_ctx.orig_vc : g_default_func_vectorcall;
    if (EPONA_UNLIKELY(!g_hook_enabled || !g_dc_ctx.active || func != g_dc_ctx.asdict_fn ||
                       func->func_code != g_dc_ctx.expected_code ||
                       PyFunction_GET_CODE(g_dc_ctx.orig_asdict_inner) != g_dc_ctx.inner_code ||
                       func->func_globals != g_dc_ctx.dc_globals ||
                       lookup_namespace_version(g_dc_ctx.dc_globals) != g_dc_ctx.dc_globals_ver ||
                       lookup_namespace_version(g_dc_ctx.dc_builtins) != g_dc_ctx.dc_builtins_ver)) {
        if (g_dc_ctx.active) g_dc_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    Py_ssize_t nargs = PyVectorcall_NARGS(nargsf);
    if (EPONA_UNLIKELY(nargs != 1)) {
        g_dc_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    PyObject *dict_factory = (PyObject *)&PyDict_Type;
    if (EPONA_UNLIKELY(kwnames != NULL)) {
        if (PyTuple_GET_SIZE(kwnames) != 1 ||
            PyUnicode_Compare(PyTuple_GET_ITEM(kwnames, 0), g_dc_ctx.s_dict_factory) != 0) {
            g_dc_ctx.fallbacks++;
            return orig_vc(func_obj, args, nargsf, kwnames);
        }
        dict_factory = args[1];
    } else {
        /* Verify func->__kwdefaults__ still maps 'dict_factory' -> dict. */
        PyObject *kwdefs = func->func_kwdefaults;
        if (EPONA_UNLIKELY(!kwdefs || !PyDict_CheckExact(kwdefs) || PyDict_GET_SIZE(kwdefs) != 1 ||
                           PyDict_GetItemWithError(kwdefs, g_dc_ctx.s_dict_factory) != (PyObject *)&PyDict_Type)) {
            if (PyErr_Occurred()) PyErr_Clear();
            g_dc_ctx.fallbacks++;
            return orig_vc(func_obj, args, nargsf, kwnames);
        }
    }

    PyObject *obj = args[0];
    DcTypePlan *plan = dc_get_plan(Py_TYPE(obj));
    if (EPONA_UNLIKELY(plan == NULL)) {
        g_dc_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }

    PyObject *orig_inner = Py_NewRef(g_dc_ctx.orig_asdict_inner);
    PyObject *res = dc_convert_instance_plan(plan, obj, dict_factory, orig_inner);
    Py_DECREF(orig_inner);
    if (EPONA_UNLIKELY(res == &g_fallback_marker)) {
        g_dc_ctx.fallbacks++;
        return orig_vc(func_obj, args, nargsf, kwnames);
    }
    if (EPONA_LIKELY(res != NULL)) {
        g_dc_ctx.hits++;
    }
    return res;
}

static PyObject *py_install_dc_asdict(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *asdict_obj = NULL;
    PyObject *inner_obj = NULL;
    PyObject *field_type = NULL;
    PyObject *field_marker = NULL;
    PyObject *builtins_dict = NULL;
    if (!PyArg_ParseTuple(args, "OOOOO", &asdict_obj, &inner_obj, &field_type,
                          &field_marker, &builtins_dict)) {
        return NULL;
    }
    if (!PyFunction_Check(asdict_obj) || !PyFunction_Check(inner_obj) ||
        !PyType_Check(field_type) || !PyDict_CheckExact(builtins_dict)) {
        Py_RETURN_FALSE;
    }
    PyFunctionObject *fn = (PyFunctionObject *)asdict_obj;
    if (!fn->func_globals || !PyDict_CheckExact(fn->func_globals) || !fn->vectorcall) {
        Py_RETURN_FALSE;
    }
    if (g_dc_ctx.active && g_dc_ctx.asdict_fn == fn) {
        Py_RETURN_TRUE;
    }
    dc_uninstall_internal();

    g_dc_ctx.s_dataclass_fields = PyUnicode_InternFromString("__dataclass_fields__");
    g_dc_ctx.s_dict_factory = PyUnicode_InternFromString("dict_factory");
    g_dc_ctx.s_field_type = PyUnicode_InternFromString("_field_type");
    g_dc_ctx.s_name = PyUnicode_InternFromString("name");
    if (!g_dc_ctx.s_dataclass_fields || !g_dc_ctx.s_dict_factory ||
        !g_dc_ctx.s_field_type || !g_dc_ctx.s_name) {
        dc_uninstall_internal();
        return NULL;
    }

    g_dc_ctx.asdict_fn = (PyFunctionObject *)Py_NewRef(asdict_obj);
    g_dc_ctx.expected_code = Py_NewRef(fn->func_code);
    g_dc_ctx.inner_code = Py_NewRef(PyFunction_GET_CODE(inner_obj));
    g_dc_ctx.dc_globals = Py_NewRef(fn->func_globals);
    g_dc_ctx.dc_builtins = Py_NewRef(builtins_dict);
    g_dc_ctx.orig_asdict_inner = Py_NewRef(inner_obj);
    g_dc_ctx.field_type = Py_NewRef(field_type);
    g_dc_ctx.field_marker = Py_NewRef(field_marker);
    g_dc_ctx.orig_vc = fn->vectorcall;
    g_dc_ctx.dc_globals_ver = lookup_namespace_version(fn->func_globals);
    g_dc_ctx.dc_builtins_ver = lookup_namespace_version(builtins_dict);
    g_dc_ctx.hits = 0;
    g_dc_ctx.fallbacks = 0;
    g_dc_ctx.active = 1;

    if (fn->func_code && PyCode_Check(fn->func_code)) {
        ((PyCodeObject *)fn->func_code)->co_version = 0;
    }
    fn->func_version = 0;
    PyFunction_SetVectorcall(fn, dc_asdict_vectorcall);
    Py_RETURN_TRUE;
}

static PyObject *py_uninstall_dc_asdict(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    dc_uninstall_internal();
    Py_RETURN_NONE;
}

static PyObject *py_dc_asdict_stats(PyObject *self, PyObject *Py_UNUSED(ignored)) {
    (void)self;
    return Py_BuildValue("(KK)", (unsigned long long)g_dc_ctx.hits,
                         (unsigned long long)g_dc_ctx.fallbacks);
}

#endif /* EPONA_PY_312 */
#endif /* EPONA_DATACLASS_FAST_H */
