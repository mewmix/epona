/* Research implementation for the pinned CPython 3.12 encoder source. */
extern bool za_json_unescaped_ascii(const unsigned char *data, size_t length);

/* Return 0 before touching the writer if CPython's original path must run. */
static int
try_write_quoted_ascii(PyEncoderObject *s, _PyUnicodeWriter *writer, PyObject *obj)
{
    if ((s->fast_encode != (PyCFunction)py_encode_basestring_ascii &&
         s->fast_encode != (PyCFunction)py_encode_basestring) ||
        !PyUnicode_CheckExact(obj) || !PyUnicode_IS_ASCII(obj) ||
        writer->kind > PyUnicode_1BYTE_KIND) {
        return 0;
    }
    Py_ssize_t length = PyUnicode_GET_LENGTH(obj);
    if (length > PY_SSIZE_T_MAX - 2) {
        return 0;
    }
    const unsigned char *text = PyUnicode_1BYTE_DATA(obj);
    if (length >= 16) {
        if (!za_json_unescaped_ascii(text, (size_t)length)) {
            return 0;
        }
    }
    else {
        for (Py_ssize_t i = 0; i < length; i++) {
            if (!S_CHAR(text[i])) {
                return 0;
            }
        }
    }
    if (_PyUnicodeWriter_Prepare(writer, length + 2, 127) < 0) {
        return -1;
    }
    Py_UCS1 *out = (Py_UCS1 *)writer->data + writer->pos;
    out[0] = '"';
    memcpy(out + 1, text, (size_t)length);
    out[length + 1] = '"';
    writer->pos += length + 2;
    return 1;
}
