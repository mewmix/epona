#ifndef EPONA_GUARDED_REGION_H
#define EPONA_GUARDED_REGION_H

#if EPONA_PY_312
/* Like GuardedLookup, this is a guard on an existing context kernel. Never
 * retain an application function, closure or its inputs via the code cache. */
typedef struct {
    ZaCtxKernel kernel;
    ZaCtxKernel vm;
    PyObject *capsule;
    PyObject *guards;
} GuardedRegion;

static PyObject *run_guarded_region(const void *context, PyObject *const *args,
                                    Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    const GuardedRegion *plan = context;
    PyThreadState *ts = PyThreadState_Get();
    struct _gc_runtime_state *gc = &ts->interp->gc;
    struct gc_generation *young = &gc->generations[0];
    if ((gc->callbacks && PyList_GET_SIZE(gc->callbacks)) ||
        (gc->enabled && young->threshold && young->count >= young->threshold - 32))
        goto miss;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(plan->guards); i += 2) {
        PyObject *fn = PyWeakref_GET_OBJECT(PyTuple_GET_ITEM(plan->guards, i));
        PyObject *code = PyWeakref_GET_OBJECT(PyTuple_GET_ITEM(plan->guards, i + 1));
        if (!PyFunction_Check(fn) || PyFunction_GET_CODE(fn) != code ||
            epona_monitoring_active(ts, (PyCodeObject *)code)) goto miss;
    }
    return plan->vm.fn(plan->vm.ctx, args, nargs, globals, guard_failed);
miss:
    *guard_failed = 1;
    return NULL;
}

static void free_guarded_region(PyObject *capsule) {
    GuardedRegion *plan = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!plan) return;
    Py_DECREF(plan->capsule);
    Py_DECREF(plan->guards);
    PyMem_Free(plan);
}

static PyObject *py_guarded_region_kernel(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *vm, *guards;
    if (!PyArg_ParseTuple(args, "OO!", &vm, &PyTuple_Type, &guards)) return NULL;
    ZaCtxKernel *kernel = PyCapsule_GetPointer(vm, "epona.ctx_native_fn");
    if (!kernel) return NULL;
    Py_ssize_t count = PyTuple_GET_SIZE(guards);
    if (count < 2 || count > 10 || count % 2) Py_RETURN_NONE;
    for (Py_ssize_t i = 0; i < count; i++)
        if (!PyWeakref_CheckRef(PyTuple_GET_ITEM(guards, i))) Py_RETURN_NONE;
    GuardedRegion *plan = PyMem_Calloc(1, sizeof(*plan));
    if (!plan) return PyErr_NoMemory();
    plan->kernel = (ZaCtxKernel){run_guarded_region, plan};
    plan->vm = *kernel;
    PyObject *result = PyCapsule_New(plan, "epona.ctx_native_fn", free_guarded_region);
    if (!result) {
        PyMem_Free(plan);
        return NULL;
    }
    plan->capsule = Py_NewRef(vm);
    plan->guards = Py_NewRef(guards);
    return result;
}
#endif
#endif
