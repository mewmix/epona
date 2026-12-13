// Diagnostic only. Single-threaded CPython with the GIL. Count requests,
// including the final result, while preserving all allocator semantics.
#include <Python.h>
static PyMemAllocatorEx orig;
static size_t events, bytes;
static void *alloc(void *c, size_t n) {
    ++events; bytes += n;
    return orig.malloc(orig.ctx, n);
}
static void *zero(void *c, size_t n, size_t size) {
    ++events; bytes += n*size;
    return orig.calloc(orig.ctx, n, size);
}
static void *resize(void *c, void *p, size_t n) {
    ++events; bytes += n;
    return orig.realloc(orig.ctx, p, n);
}
static void release(void *c, void *p) { orig.free(orig.ctx,p); }
static PyObject *measure(PyObject *self, PyObject *args) {
    PyObject *fn, *inputs;
    if (!PyArg_ParseTuple(args,"OO!",&fn,&PyTuple_Type,&inputs)) return NULL;
    PyMemAllocatorEx wrapper = {NULL,alloc,zero,resize,release};
    PyMem_GetAllocator(PYMEM_DOMAIN_OBJ,&orig);
    events = bytes = 0;
    PyMem_SetAllocator(PYMEM_DOMAIN_OBJ,&wrapper);
    PyObject *answer = PyObject_CallObject(fn,inputs);
    PyMem_SetAllocator(PYMEM_DOMAIN_OBJ,&orig);
    if (!answer) return NULL;
    return Py_BuildValue("(Nnn)",answer,(Py_ssize_t)events,(Py_ssize_t)bytes);
}
static PyMethodDef methods[] = {{"measure",measure,METH_VARARGS,NULL},{NULL}};
static struct PyModuleDef mod = {PyModuleDef_HEAD_INIT,"alloc_probe",NULL,-1,methods};
PyMODINIT_FUNC PyInit_alloc_probe(void) {return PyModule_Create(&mod);}
