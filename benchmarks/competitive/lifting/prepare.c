/* Diagnostic-only timer target. Same private provider and ownership as module_core.c. */
#include <Python.h>
#include "aggregate.h"

int prepare_only(PyObject *capsule, PyObject *rows, PyObject *field,
                 PyObject *other, int flags, int repeats) {
    const EponaAggregateProvider *p = PyCapsule_GetPointer(capsule, EPONA_AGGREGATE_PROVIDER);
    if (!p || repeats < 1) return 0;
    for (int i = 0; i < repeats; ++i) {
        EponaAggregate a = {0};
        int ok = p->prepare(rows, field, other == Py_None ? NULL : other, AG_QUADRATIC, flags, &a);
        PyMem_Free(a.keys);
        if (!ok) return 0;
    }
    return 1;
}
