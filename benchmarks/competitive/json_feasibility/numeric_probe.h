/* C boundary for the numeric research kernels. CPython owns the grammar,
 * hooks, allocation, exceptions and every conversion outside the guards. */
extern int epona_el(const char *, size_t, double *);
extern size_t epona_dragon(double, char *);
extern size_t epona_reciprocal(uint64_t, char *);
extern size_t epona_simd(uint64_t, char *);
extern int epona_ifma_available(void);

#ifdef EPONA_NUMBER_EL
static PyObject *
number_try_float(const void *data, int kind, Py_ssize_t start, Py_ssize_t length)
{
    char scratch[64];
    if (length <= 0 || length > (Py_ssize_t)sizeof(scratch))
        return NULL;
    const char *text;
    if (kind == PyUnicode_1BYTE_KIND) {
        text = (const char *)data + start;
    }
    else {
        for (Py_ssize_t i = 0; i < length; ++i) {
            Py_UCS4 unit = PyUnicode_READ(kind, data, start + i);
            if (unit > 127)
                return NULL;
            scratch[i] = (char)unit;
        }
        text = scratch;
    }
    double value;
    return epona_el(text, (size_t)length, &value) ? PyFloat_FromDouble(value) : NULL;
}
#endif

static PyObject *
number_float(PyObject *obj)
{
#ifdef EPONA_NUMBER_DRAGON
    if (PyFloat_CheckExact(obj)) {
        char text[32];
        size_t n = epona_dragon(PyFloat_AS_DOUBLE(obj), text);
        if (n)
            return PyUnicode_FromStringAndSize(text, (Py_ssize_t)n);
    }
#endif
    return PyFloat_Type.tp_repr(obj);
}

static PyObject *
number_long(PyObject *obj)
{
#if defined(EPONA_NUMBER_RECIPROCAL) || defined(EPONA_NUMBER_SIMD)
    if (PyLong_CheckExact(obj)) {
        int overflow;
        long long value = PyLong_AsLongLongAndOverflow(obj, &overflow);
        if (PyErr_Occurred())
            return NULL;
        if (!overflow) {
            char text[32];
            char *digits = text;
            if (value < 0)
                *digits++ = '-';
            /* Unsigned subtraction also handles INT64_MIN. The result has
             * at most 19 digits, below CPython's minimum configurable limit. */
            uint64_t magnitude = value < 0 ? 0 - (uint64_t)value : (uint64_t)value;
#ifdef EPONA_NUMBER_SIMD
            size_t n = epona_simd(magnitude, digits);
#else
            size_t n = epona_reciprocal(magnitude, digits);
#endif
            return PyUnicode_FromStringAndSize(text, (Py_ssize_t)(digits - text + n));
        }
    }
#endif
    return PyLong_Type.tp_repr(obj);
}

static PyObject *
number_text(PyObject *self, PyObject *obj)
{
    if (PyFloat_CheckExact(obj))
        return number_float(obj);
    if (PyLong_CheckExact(obj))
        return number_long(obj);
    return PyObject_Str(obj);
}

static PyObject *
number_parse(PyObject *self, PyObject *obj)
{
#ifdef EPONA_NUMBER_EL
    if (PyUnicode_CheckExact(obj)) {
        PyObject *parsed = number_try_float(PyUnicode_DATA(obj), PyUnicode_KIND(obj),
                                           0, PyUnicode_GET_LENGTH(obj));
        if (parsed || PyErr_Occurred())
            return parsed;
    }
#endif
    return PyFloat_FromString(obj);
}

static PyObject *
number_ifma(PyObject *self, PyObject *unused)
{
    return PyBool_FromLong(epona_ifma_available());
}
