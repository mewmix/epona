#define Py_LIMITED_API 0x030B0000
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "set_rows.h"
#include "set_batch.h"
#include "aggregate.h"

extern int za_record_step(void *, const void *, size_t);
static PyObject *py_record_step(PyObject *module, PyObject *unused) {
    return PyCapsule_New((void *)za_record_step, "epona.record_step.v1", NULL);
}

extern void za_fold_column(EponaAggregate *, size_t);
extern PyObject *za_aggregate(PyObject *, const EponaAggregate *, int, int, const int64_t *);
extern int za_convolve_i64_fast(const int64_t *a, size_t na, const int64_t *b, size_t nb,
                                int64_t *out, size_t out_len, uint8_t mode, uint8_t algo,
                                uint8_t variant, uint8_t *out_num_primes);
extern int za_convolve_i64_to_i256_limbs(const int64_t *a, size_t na, const int64_t *b, size_t nb,
                                         uint64_t *out_limbs, size_t out_len, uint8_t mode,
                                         uint8_t algo, uint8_t variant, uint8_t *out_num_primes);
extern int za_exact_float_ss(const double *vals, size_t n, uint64_t *out_num_lo,
                             uint64_t *out_sx_lo, uint8_t *out_sx_neg, int32_t *out_e0);

static PyObject *py_aggregate_region(PyObject *module, PyObject *args) {
    PyObject *capsule, *rows, *queries, *coeffs = NULL, *weights = NULL;
    int64_t coefficients[20];
    int op, flags;
    if (!PyArg_ParseTuple(args, "OOOii|OO:_aggregate_region", &capsule, &rows, &queries,
                          &op, &flags, &coeffs, &weights)) return NULL;
    if ((flags & (AG_SINGLE | AG_DELTA | AG_FIELD)) &&
        (op != AG_QUADRATIC || ((flags & AG_PAIRS) && !(flags & AG_SINGLE)) ||
         ((flags & AG_SINGLE) && !(flags & AG_SCALAR)) ||
         ((flags & AG_DELTA) && (!(flags & AG_SINGLE) || (flags & AG_ZIP))) ||
         ((flags & AG_FIELD) && weights))) return za_return_fallback(module);
    if (!!weights != !!(flags & (AG_ZIP | AG_DELTA)) || (weights && (flags & AG_PAIRS)))
        return za_return_fallback(module);
    if (op == AG_QUADRATIC || op == AG_PIECE || op == AG_VECTOR || op == AG_GROUP) {
        int count = op == AG_PIECE ? 20 : op == AG_VECTOR ? 12 : 6;
        if ((op == AG_VECTOR || op == AG_GROUP) && flags != AG_PAIRS) return za_return_fallback(module);
        if (!coeffs || !PyTuple_CheckExact(coeffs) || PyTuple_Size(coeffs) != count ||
            (flags & ~(AG_SCALAR | AG_PAIRS | AG_ZIP | AG_SINGLE | AG_DELTA | AG_FIELD))) return za_return_fallback(module);
        for (int i = 0; i < count; i++) {
            PyObject *c = PyTuple_GetItem(coeffs, i);
            if (!PyLong_CheckExact(c)) return za_return_fallback(module);
            int overflow;
            coefficients[i] = PyLong_AsLongLongAndOverflow(c, &overflow);
            if (overflow) return za_return_fallback(module);
            /* Weighted terms need one more i64 factor. Reserve 22 coefficient bits. */
            if (op != AG_GROUP && op != AG_VECTOR && (flags & (AG_PAIRS | AG_ZIP)) &&
                (op != AG_PIECE || i >= 2) &&
                (coefficients[i] < -4194304 || coefficients[i] > 4194304))
                return za_return_fallback(module);
        }
    } else if (coeffs || weights) return za_return_fallback(module);
    const EponaAggregateProvider *provider = PyCapsule_GetPointer(capsule, EPONA_AGGREGATE_PROVIDER);
    if (!provider) return NULL;
    EponaAggregate batch = {0};
    if (op == AG_QUADRATIC) {
        batch.fold = za_fold_column;
        batch.squares = coefficients[3] != 0;
    }
    PyObject *result = NULL;
    if (provider->prepare(rows, queries, weights, op, flags, &batch))
        result = za_aggregate(module, &batch, op, flags, coefficients);
    PyMem_Free(batch.keys);
    if (result) return result;
    if (PyErr_Occurred()) {
        if (!PyErr_ExceptionMatches(PyExc_MemoryError)) return NULL;
        PyErr_Clear();
    }
    return za_return_fallback(module);
}

/* =========================================================================
 * Shared ABI structs matching native/schema_engine.zig
 * ========================================================================= */

typedef struct {
    uint8_t kind;
    uint8_t _pad0;
    uint16_t _pad1;
    uint32_t flags;
    int64_t min_i;
    int64_t max_i;
    double min_f;
    double max_f;
    uint32_t child_start;
    uint32_t child_count;
} SchemaNode;

typedef struct {
    PyObject *name;
    uint32_t node_idx;
    uint8_t required;
    uint8_t _pad0;
    uint16_t _pad1;
    PyObject *default_val;
} StructField;

typedef struct {
    uint8_t kind;
    uint8_t _pad0;
    uint16_t param;
} BinFieldDesc;

typedef struct {
    PyObject *shift_64;
    PyObject *mask_64;
    PyObject *zero_int;
    PyObject *guard_fallback;
    PyObject *str_dict;
    PyObject *str_fields_set;
    PyObject *str_extra;
    PyObject *str_private;
    PyTypeObject *verified_str_type;
    PyTypeObject *schema_type;
    allocfunc schema_alloc;
    PyTypeObject *bin_schema_type;
    allocfunc bin_schema_alloc;
    PyTypeObject *lazy_record_type;
    allocfunc lazy_record_alloc;
    PyTypeObject *modring_type;
    allocfunc modring_alloc;
    PyTypeObject *html_escaper_type;
    allocfunc html_escaper_alloc;
    PyTypeObject *nx_link_pred_iter_type;
    allocfunc nx_link_pred_iter_alloc;
    uint64_t decimal_reads;
    uint64_t decimal_writes;
    struct {
        uint64_t encode_attempts, encode_hits, encode_fallbacks, encode_bytes, encode_decimals;
        uint64_t decode_attempts, decode_hits, decode_fallbacks, decode_bytes;
        uint64_t reasons[12];
        int detailed;
    } json_decimal;
    uint64_t prepared_batches;
    uint64_t prepared_rows;
} ModuleState;

#include "json_decimal.h"

typedef struct {
    PyObject_HEAD
    PyObject *module_ref;
    SchemaNode *nodes;
    size_t node_count;
    uint32_t *children;
    size_t children_count;
    StructField *fields;
    size_t fields_count;
    uint32_t root_idx;
    PyObject *pydantic_cls;       /* Optional bound Pydantic model class for C-level construct */
    allocfunc pydantic_alloc;
    PyObject *pydantic_fields_set; /* Pre-built set/frozenset of all fields */
    PyObject *descr_dict;
    PyObject *descr_fields_set;
    PyObject *descr_extra;
    PyObject *descr_private;
    descrsetfunc set_dict;
    descrsetfunc set_fields_set;
    descrsetfunc set_extra;
    descrsetfunc set_private;
    int pydantic_has_defaults;
    uint64_t hits;
    uint64_t fallbacks;
} SchemaObject;

typedef struct {
    PyObject_HEAD
    PyObject *module_ref;
    BinFieldDesc *fields;
    size_t field_count;
    PyObject **names;
    int exact_len;
} BinarySchemaObject;

typedef struct {
    PyObject_HEAD
    BinarySchemaObject *schema;
    PyObject *raw_bytes; /* owns a bytes object (or pinned copy) */
    const uint8_t *data_ptr;
    size_t data_len;
    uint32_t *offsets;
    uint32_t *lengths;
    PyObject **cache;
} LazyRecordObject;

/* =========================================================================
 * C Helpers exported to Zig (strictly CPython 3.11+ Limited API)
 * ========================================================================= */

PyObject *za_return_fallback(PyObject *module) {
    ModuleState *st = PyModule_GetState(module);
    Py_INCREF(st->guard_fallback);
    return st->guard_fallback;
}

PyObject *za_borrowed_fallback(PyObject *module) {
    ModuleState *st = PyModule_GetState(module);
    return st->guard_fallback;
}

PyObject *za_return_none(void) {
    Py_INCREF(Py_None);
    return Py_None;
}

PyObject *za_borrowed_none(void) {
    return Py_None;
}

PyObject *za_return_bool(int v) {
    PyObject *o = v ? Py_True : Py_False;
    Py_INCREF(o);
    return o;
}

PyObject *za_inc_ref(PyObject *o) {
    Py_INCREF(o);
    return o;
}

PyObject *za_set_value_error(const char *msg) { PyErr_SetString(PyExc_ValueError, msg); return NULL; }
PyObject *za_set_type_error(const char *msg) { PyErr_SetString(PyExc_TypeError, msg); return NULL; }
PyObject *za_set_memory_error(const char *msg) { PyErr_SetString(PyExc_MemoryError, msg); return NULL; }
int za_unicode_decode_error_matches(void) { return PyErr_ExceptionMatches(PyExc_UnicodeDecodeError); }

int za_is_long_exact(PyObject *o) { return PyLong_CheckExact(o); }
int za_is_bool(PyObject *o) { return PyBool_Check(o); }
int za_is_float_exact(PyObject *o) { return PyFloat_CheckExact(o); }
int za_is_unicode_exact(PyObject *o) { return PyUnicode_CheckExact(o); }
int za_is_bytes_exact(PyObject *o) { return PyBytes_CheckExact(o); }
int za_is_bytes_or_sub(PyObject *o) { return PyBytes_Check(o); }
int za_is_bytearray_exact(PyObject *o) { return PyByteArray_CheckExact(o); }
int za_is_list_exact(PyObject *o) { return PyList_CheckExact(o); }
int za_is_tuple_exact(PyObject *o) { return PyTuple_CheckExact(o); }
int za_is_dict_exact(PyObject *o) { return PyDict_CheckExact(o); }
int za_is_unicode(PyObject *o) { return PyUnicode_Check(o); }

PyObject *za_call_one(PyObject *callable, PyObject *arg) {
    return PyObject_CallFunctionObjArgs(callable, arg, NULL);
}

int za_list_append(PyObject *list, PyObject *item) {
    return PyList_Append(list, item);
}

int za_is_verified_str(PyObject *module, PyObject *o) {
    ModuleState *st = PyModule_GetState(module);
    return Py_IS_TYPE(o, st->verified_str_type);
}

PyObject *za_new_verified_str(PyObject *module, const char *ptr, Py_ssize_t len) {
    ModuleState *st = PyModule_GetState(module);
    PyObject *tmp = PyUnicode_FromStringAndSize(ptr, len);
    if (!tmp) return NULL;
    PyObject *vs = PyObject_CallFunctionObjArgs((PyObject *)st->verified_str_type, tmp, NULL);
    Py_DECREF(tmp);
    return vs;
}

PyObject *za_list_get_borrowed(PyObject *list, Py_ssize_t idx) { return PyList_GetItem(list, idx); }
void za_list_set_steal(PyObject *list, Py_ssize_t idx, PyObject *item) { PyList_SetItem(list, idx, item); }
PyObject *za_tuple_get_borrowed(PyObject *tup, Py_ssize_t idx) { return PyTuple_GetItem(tup, idx); }
void za_tuple_set_steal(PyObject *tup, Py_ssize_t idx, PyObject *item) { PyTuple_SetItem(tup, idx, item); }
PyObject *za_dict_get_borrowed(PyObject *dict, PyObject *key) { return PyDict_GetItem(dict, key); }

PyObject *za_long_from_limbs(PyObject *module, const uint64_t *limbs, size_t count) {
    ModuleState *st = PyModule_GetState(module);
    PyObject *value = PyLong_FromUnsignedLongLong(limbs[0]);
    for (size_t i = 1; value && i < count; i++) {
        PyObject *shifted = PyNumber_Lshift(value, st->shift_64);
        Py_DECREF(value);
        value = shifted;
        if (shifted && limbs[i]) {
            PyObject *low = PyLong_FromUnsignedLongLong(limbs[i]);
            value = low ? PyNumber_Or(shifted, low) : NULL;
            Py_XDECREF(low);
            Py_DECREF(shifted);
        }
    }
    return value;
}

static inline void write_u64_be(uint8_t *dst, uint64_t v) {
    dst[0] = (uint8_t)(v >> 56);
    dst[1] = (uint8_t)(v >> 48);
    dst[2] = (uint8_t)(v >> 40);
    dst[3] = (uint8_t)(v >> 32);
    dst[4] = (uint8_t)(v >> 24);
    dst[5] = (uint8_t)(v >> 16);
    dst[6] = (uint8_t)(v >> 8);
    dst[7] = (uint8_t)(v);
}

static int extract_nonneg_u256_limbs(ModuleState *st, PyObject *nonneg, uint64_t limbs[4]) {
    Py_INCREF(nonneg);
    PyObject *cur = nonneg;
    for (int i = 3; i >= 0; i--) {
        PyObject *low = PyNumber_And(cur, st->mask_64);
        if (!low) { Py_DECREF(cur); PyErr_Clear(); return -1; }
        unsigned long long v = PyLong_AsUnsignedLongLong(low);
        Py_DECREF(low);
        if (v == (unsigned long long)-1 && PyErr_Occurred()) {
            Py_DECREF(cur);
            PyErr_Clear();
            return -1;
        }
        limbs[i] = (uint64_t)v;
        PyObject *next = PyNumber_Rshift(cur, st->shift_64);
        Py_DECREF(cur);
        if (!next) { PyErr_Clear(); return -1; }
        cur = next;
    }
    int nonzero = PyObject_IsTrue(cur);
    Py_DECREF(cur);
    if (nonzero != 0) {
        if (nonzero < 0) PyErr_Clear();
        return -1;
    }
    return 0;
}

int za_long_to_be32(PyObject *module, PyObject *obj, int is_signed, uint16_t bits, uint8_t out[32]) {
    if (bits < 8 || bits > 256 || (bits & 7u) != 0) return -1;
    size_t pad = 32 - (size_t)(bits >> 3);
    ModuleState *st = PyModule_GetState(module);

    if (!is_signed) {
        unsigned long long u = PyLong_AsUnsignedLongLong(obj);
        if (!(u == (unsigned long long)-1 && PyErr_Occurred())) {
            if (bits < 64 && u >= (1ULL << bits)) return -1;
            memset(out, 0, 24);
            write_u64_be(out + 24, (uint64_t)u);
            return 0;
        }
        PyErr_Clear();
        if (bits <= 64) return -1;
        int is_neg = PyObject_RichCompareBool(obj, st->zero_int, Py_LT);
        if (is_neg != 0) {
            if (is_neg < 0) PyErr_Clear();
            return -1;
        }
        uint64_t limbs[4];
        if (extract_nonneg_u256_limbs(st, obj, limbs) < 0) return -1;
        for (int i = 0; i < 4; i++) write_u64_be(out + i * 8, limbs[i]);
        uint8_t acc = 0;
        for (size_t i = 0; i < pad; i++) acc |= out[i];
        return acc == 0 ? 0 : -1;
    }

    int ov = 0;
    long long s = PyLong_AsLongLongAndOverflow(obj, &ov);
    if (ov == 0 && !(s == -1 && PyErr_Occurred())) {
        if (bits < 64) {
            int64_t hi = (1LL << (bits - 1)) - 1;
            int64_t lo = -(1LL << (bits - 1));
            if (s < lo || s > hi) return -1;
        }
        memset(out, s < 0 ? 0xff : 0x00, 24);
        write_u64_be(out + 24, (uint64_t)s);
        return 0;
    }
    if (PyErr_Occurred()) PyErr_Clear();
    if (bits <= 64) return -1;

    int is_neg = PyObject_RichCompareBool(obj, st->zero_int, Py_LT);
    if (is_neg < 0) { PyErr_Clear(); return -1; }
    if (!is_neg) {
        uint64_t limbs[4];
        if (extract_nonneg_u256_limbs(st, obj, limbs) < 0) return -1;
        for (int i = 0; i < 4; i++) write_u64_be(out + i * 8, limbs[i]);
        uint8_t acc = 0;
        for (size_t i = 0; i < pad; i++) acc |= out[i];
        if (acc != 0 || (out[pad] & 0x80) != 0) return -1;
        return 0;
    } else {
        PyObject *inv = PyNumber_Invert(obj);
        if (!inv) { PyErr_Clear(); return -1; }
        uint64_t limbs[4];
        int rc = extract_nonneg_u256_limbs(st, inv, limbs);
        Py_DECREF(inv);
        if (rc < 0) return -1;
        for (int i = 0; i < 4; i++) write_u64_be(out + i * 8, ~limbs[i]);
        uint8_t all_ff = 0xff;
        for (size_t i = 0; i < pad; i++) all_ff &= out[i];
        if (all_ff != 0xff || (out[pad] & 0x80) == 0) return -1;
        return 0;
    }
}

int za_get_readonly_buffer(PyObject *obj, const uint8_t **out_ptr, size_t *out_len, Py_buffer *out_view) {
    if (PyObject_GetBuffer(obj, out_view, PyBUF_SIMPLE) < 0) {
        return -1;
    }
    *out_ptr = (const uint8_t *)out_view->buf;
    *out_len = (size_t)out_view->len;
    return 0;
}

void za_release_buffer(Py_buffer *view) {
    PyBuffer_Release(view);
}

int za_get_f64_contiguous_buffer(PyObject *obj, const uint8_t **out_ptr, size_t *out_len, Py_buffer *out_view) {
    if (PyObject_GetBuffer(obj, out_view, PyBUF_FORMAT | PyBUF_STRIDES | PyBUF_C_CONTIGUOUS) < 0) {
        return -1;
    }
    int ok = 1;
    if (out_view->ndim != 1 || out_view->itemsize != (Py_ssize_t)sizeof(double) ||
        out_view->len < 0 || out_view->shape == NULL || out_view->strides == NULL ||
        out_view->strides[0] != (Py_ssize_t)sizeof(double) ||
        out_view->format == NULL) {
        ok = 0;
    } else if ((size_t)out_view->len != (size_t)out_view->shape[0] * sizeof(double)) {
        ok = 0;
    } else {
        const char *fmt = out_view->format;
#if defined(__BYTE_ORDER__) && defined(__ORDER_BIG_ENDIAN__) && (__BYTE_ORDER__ == __ORDER_BIG_ENDIAN__)
        const char *native_fmt = ">d";
#else
        const char *native_fmt = "<d";
#endif
        if (!(strcmp(fmt, "d") == 0 || strcmp(fmt, "=d") == 0 ||
              strcmp(fmt, "@d") == 0 || strcmp(fmt, native_fmt) == 0)) {
            ok = 0;
        }
    }
    if (!ok) {
        PyBuffer_Release(out_view);
        return -1;
    }
    *out_ptr = (const uint8_t *)out_view->buf;
    *out_len = (size_t)out_view->len;
    return 0;
}

/* =========================================================================
 * External Zig symbols
 * ========================================================================= */

extern PyObject *za_try_unhex(PyObject *, PyObject *, int);
extern PyObject *za_try_hex_encode(PyObject *, PyObject *);
extern PyObject *za_try_is_ascii(PyObject *, PyObject *);
extern PyObject *za_try_count_byte(PyObject *, PyObject *, int);
extern PyObject *za_try_xor_bytes(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_byte_freq(PyObject *, PyObject *);
extern PyObject *za_try_sum_list(PyObject *, PyObject *);
extern PyObject *za_try_dot_list(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_fused_filter_affine_sum(PyObject *, PyObject *, int, double, double, double);
extern PyObject *za_try_fused_filter_affine_sum_i64(PyObject *, PyObject *, int, int64_t, int64_t, int64_t, int64_t);
extern PyObject *za_try_affine_map_f64(PyObject *, PyObject *, double, double);
extern PyObject *za_try_mean_var_f64(PyObject *, PyObject *, int);
extern PyObject *za_try_buffer_dot_f64(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_parallel_unhex_batch(PyObject *, PyObject *, int);
extern PyObject *za_validate_ascii_str(PyObject *, PyObject *, int);
extern PyObject *za_try_sum_i64_seq(PyObject *, PyObject *, int64_t);
typedef struct {
    int64_t lit[7];
    int8_t arg_idx[7];
    uint8_t has_divisor;
} ZaAffinePlan;

extern PyObject *za_try_range_sum_0(PyObject *, PyObject *);
extern PyObject *za_try_affine_plan(PyObject *, const ZaAffinePlan *, PyObject *const *, Py_ssize_t);
extern PyObject *za_try_affine_range_sum(PyObject *, PyObject *, PyObject *, PyObject *,
                                        PyObject *, PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_sum_f64_loop(PyObject *, PyObject *, double);
extern PyObject *za_try_dot_i64_loop(PyObject *, PyObject *, PyObject *, int64_t);
extern PyObject *za_try_dot_f64_loop(PyObject *, PyObject *, PyObject *, double);
extern PyObject *za_try_first_index_cmp_i64(PyObject *, PyObject *, int, int64_t, int64_t, int64_t);
extern PyObject *za_try_count_cmp_i64(PyObject *, PyObject *, int, int64_t, int64_t, int64_t);
extern PyObject *za_try_count_cmp_f64(PyObject *, PyObject *, int, double, int64_t, int64_t);
extern PyObject *za_try_minmax_i64_seq(PyObject *, PyObject *, int);
extern PyObject *za_try_minmax_f64_seq(PyObject *, PyObject *, int);
extern PyObject *za_try_count_byte_exact(PyObject *, PyObject *, PyObject *, int64_t);
extern PyObject *za_try_count_byte_i64(PyObject *, PyObject *, int64_t, int64_t);
extern void za_deinit_pools(void);

extern PyObject *za_schema_check(
    PyObject *, const SchemaNode *, size_t, const uint32_t *, size_t,
    const StructField *, size_t, uint32_t, PyObject *
);
extern PyObject *za_schema_validate(
    PyObject *, const SchemaNode *, size_t, const uint32_t *, size_t,
    const StructField *, size_t, uint32_t, PyObject *
);
extern PyObject *za_schema_validate_batch(
    PyObject *, const SchemaNode *, size_t, const uint32_t *, size_t,
    const StructField *, size_t, uint32_t, PyObject *
);
extern PyObject *za_schema_filter_sum_f64(
    PyObject *, PyObject *, PyObject *, int, double, PyObject *
);

extern PyObject *za_bin_decode(
    PyObject *, const BinFieldDesc *, size_t, PyObject *const *, int, int, PyObject *
);
extern int za_bin_scan_lazy(
    const BinFieldDesc *, size_t, int, const uint8_t *, size_t, uint32_t *, uint32_t *
);
extern PyObject *za_bin_decode_field_at(
    PyObject *, BinFieldDesc, const uint8_t *, size_t, uint32_t
);
extern PyObject *za_bin_batch_sum_field(
    PyObject *, const BinFieldDesc *, size_t, int, size_t, PyObject *
);

extern PyObject *za_try_keccak256_bytes(PyObject *, PyObject *);
extern PyObject *za_try_keccak256_text(PyObject *, PyObject *);
extern PyObject *za_try_keccak256_hexstr(PyObject *, PyObject *);
extern PyObject *za_try_to_checksum_address(PyObject *, PyObject *);
extern PyObject *za_try_is_checksum_address(PyObject *, PyObject *);
extern PyObject *za_try_rlp_encode(PyObject *, PyObject *);
extern PyObject *za_try_rlp_decode(PyObject *, PyObject *, int);
extern PyObject *za_try_abi_encode(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_abi_decode(
    PyObject *, PyObject *, PyObject *, int, int, PyObject *, PyObject *, PyObject *
);

typedef struct {
    uint8_t op;
    uint8_t dst;
    uint8_t a;
    uint8_t b;
    int32_t imm;
} ZaVmInst;

typedef struct {
    const ZaVmInst *code;
    uint32_t code_len;
    const uint64_t *consts;
    uint32_t consts_len;
    uint8_t param_kinds[8];
    uint8_t param_slots[8];
    uint8_t nparams;
    uint8_t nslots;
    uint8_t nregs;
    uint8_t nfresh;
    uint8_t fresh_kinds[16];
    uint8_t ret_kind;
    uint8_t ret_tuple_len;
    uint8_t ret_tuple_kinds[8];
    uint8_t stream_inputs;
    uint8_t is_recursive;
    uint8_t can_release_gil;
    uint8_t shared_slots;
    uint32_t entry_pc;
} ZaVmProgram;

typedef struct {
    int64_t lit[8];
    int8_t arg_idx[8];
} ZaPolyPlan;

typedef struct {
    int64_t lit[8];
    int8_t arg_idx[8];
    uint8_t has_mod;
    uint8_t return_b;
} ZaRecurrencePlan;

typedef struct {
    uint64_t m[4];
    uint64_t r2[4];
    uint64_t one_mont[4];
    uint64_t m0inv;
    uint64_t m_u256_lo;
    uint64_t m_u256_1;
    uint64_t m_u256_2;
    uint64_t m_u256_hi;
} ZaModRingCtx;

typedef struct {
    PyObject_HEAD
    PyObject *module_ref;
    ZaModRingCtx ctx;
} WideModRingObject;

extern PyObject *za_vm_exec(const void *, PyObject *const *, Py_ssize_t, PyObject *, int *);
extern PyObject *za_try_poly_range_sum(
    PyObject *, PyObject *, PyObject *, PyObject *, PyObject *,
    PyObject *, PyObject *, PyObject *, PyObject *
);
extern PyObject *za_try_poly_plan(PyObject *, const ZaPolyPlan *, PyObject *const *, Py_ssize_t);
extern PyObject *za_try_linear_recurrence2(
    PyObject *, PyObject *, PyObject *, PyObject *, PyObject *,
    PyObject *, PyObject *, PyObject *, PyObject *, int
);
extern PyObject *za_try_recurrence2_plan(PyObject *, const ZaRecurrencePlan *, PyObject *const *, Py_ssize_t);
extern int za_modring_init(PyObject *, PyObject *, ZaModRingCtx *);
extern PyObject *za_try_wide_modpow(PyObject *, PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_wide_modinv(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_wide_gcd(PyObject *, PyObject *, PyObject *);
extern PyObject *za_try_wide_isqrt(PyObject *, PyObject *);
extern PyObject *za_modring_chain_pow(PyObject *, const ZaModRingCtx *, PyObject *, PyObject *, int64_t);
extern PyObject *za_modring_modpow_sum(PyObject *, const ZaModRingCtx *, PyObject *, PyObject *);
extern PyObject *za_modring_modinv_batch(PyObject *, const ZaModRingCtx *, PyObject *);
extern PyObject *za_prefix_scan_i64(PyObject *, PyObject *, int);
extern PyObject *za_range_queries_i64(PyObject *, PyObject *, PyObject *, int);
extern PyObject *za_monoid_reduce_i64(PyObject *, PyObject *, int);
extern PyObject *za_groupby_i64(PyObject *, PyObject *, int);
extern PyObject *za_fused_filter_map_i64(PyObject *, PyObject *, int64_t, int64_t, int, int64_t);
extern PyObject *za_fused_zip_affine_i64(PyObject *, PyObject *, PyObject *, int64_t, int64_t, int64_t);

/* =========================================================================
 * WideModRing Type (Native-Resident u256 Montgomery Modular Arithmetic)
 * ========================================================================= */

static void WideModRing_dealloc(PyObject *self_obj) {
    WideModRingObject *self = (WideModRingObject *)self_obj;
    Py_XDECREF(self->module_ref);
    PyTypeObject *tp = Py_TYPE(self_obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(self_obj);
    Py_DECREF(tp);
}

static PyObject *WideModRing_chain_pow(PyObject *self_obj, PyObject *args) {
    WideModRingObject *self = (WideModRingObject *)self_obj;
    PyObject *seed = NULL, *exp = NULL;
    long long steps = 0;
    if (!PyArg_ParseTuple(args, "OOL", &seed, &exp, &steps)) return NULL;
    return za_modring_chain_pow(self->module_ref, &self->ctx, seed, exp, (int64_t)steps);
}

static PyObject *WideModRing_modpow_sum(PyObject *self_obj, PyObject *args) {
    WideModRingObject *self = (WideModRingObject *)self_obj;
    PyObject *bases = NULL, *exp = NULL;
    if (!PyArg_ParseTuple(args, "OO", &bases, &exp)) return NULL;
    return za_modring_modpow_sum(self->module_ref, &self->ctx, bases, exp);
}

static PyObject *WideModRing_modinv_batch(PyObject *self_obj, PyObject *arg) {
    WideModRingObject *self = (WideModRingObject *)self_obj;
    return za_modring_modinv_batch(self->module_ref, &self->ctx, arg);
}

static PyMethodDef WideModRing_methods[] = {
    {"chain_pow", WideModRing_chain_pow, METH_VARARGS, "Native-resident repeated modular exponentiation chain."},
    {"modpow_sum", WideModRing_modpow_sum, METH_VARARGS, "Native-resident sum of modular powers mod m."},
    {"modinv_batch", WideModRing_modinv_batch, METH_O, "Native-resident Montgomery's trick batch modular inversion."},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot WideModRing_slots[] = {
    {Py_tp_dealloc, WideModRing_dealloc},
    {Py_tp_methods, WideModRing_methods},
    {0, NULL}
};

static PyType_Spec WideModRing_spec = {
    .name = "_epona_core.WideModRing",
    .basicsize = sizeof(WideModRingObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = WideModRing_slots,
};

/* =========================================================================
 * VerifiedStr Type (str subtype carrying validation provenance)
 * ========================================================================= */

static PyType_Slot VerifiedStr_slots[] = {{0, NULL}};
static PyType_Spec VerifiedStr_spec = {
    .name = "_epona_core.VerifiedStr",
    .basicsize = 0,
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = VerifiedStr_slots,
};

/* =========================================================================
 * Schema Type (Tier 2 Recursive Runtime Descriptor)
 * ========================================================================= */

static void Schema_dealloc(PyObject *self_obj) {
    SchemaObject *self = (SchemaObject *)self_obj;
    if (self->fields) {
        for (size_t i = 0; i < self->fields_count; i++) {
            Py_XDECREF(self->fields[i].name);
            Py_XDECREF(self->fields[i].default_val);
        }
        free(self->fields);
    }
    free(self->children);
    free(self->nodes);
    Py_XDECREF(self->pydantic_cls);
    Py_XDECREF(self->pydantic_fields_set);
    Py_XDECREF(self->descr_dict);
    Py_XDECREF(self->descr_fields_set);
    Py_XDECREF(self->descr_extra);
    Py_XDECREF(self->descr_private);
    Py_XDECREF(self->module_ref);
    PyTypeObject *tp = Py_TYPE(self_obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(self_obj);
    Py_DECREF(tp);
}

static PyObject *Schema_try_check(PyObject *self_obj, PyObject *arg) {
    SchemaObject *self = (SchemaObject *)self_obj;
    PyObject *res = za_schema_check(
        self->module_ref,
        self->nodes, self->node_count,
        self->children, self->children_count,
        self->fields, self->fields_count,
        self->root_idx, arg
    );
    ModuleState *st = PyModule_GetState(self->module_ref);
    if (res == st->guard_fallback) self->fallbacks++; else if (res) self->hits++;
    return res;
}

static PyObject *Schema_try_validate(PyObject *self_obj, PyObject *arg) {
    SchemaObject *self = (SchemaObject *)self_obj;
    return za_schema_validate(
        self->module_ref,
        self->nodes, self->node_count,
        self->children, self->children_count,
        self->fields, self->fields_count,
        self->root_idx, arg
    );
}

static int resolve_descr(PyObject *cls, PyObject *name, PyObject **out_descr, descrsetfunc *out_set) {
    PyObject *mro = PyObject_GetAttrString(cls, "__mro__");
    if (!mro) return -1;
    Py_ssize_t n = PyTuple_Size(mro);
    PyObject *found = NULL;
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *base = PyTuple_GetItem(mro, i);
        PyObject *dict = PyObject_GetAttrString(base, "__dict__");
        if (!dict) { PyErr_Clear(); continue; }
        PyObject *d = PyObject_GetItem(dict, name);
        Py_DECREF(dict);
        if (d) { found = d; break; }
        PyErr_Clear();
    }
    Py_DECREF(mro);
    if (!found) return -1;
    descrsetfunc fn = (descrsetfunc)PyType_GetSlot(Py_TYPE(found), Py_tp_descr_set);
    if (!fn) { Py_DECREF(found); return -1; }
    Py_XDECREF(*out_descr);
    *out_descr = found;
    *out_set = fn;
    return 0;
}

static PyObject *Schema_bind_pydantic(PyObject *self_obj, PyObject *args) {
    SchemaObject *self = (SchemaObject *)self_obj;
    ModuleState *st = PyModule_GetState(self->module_ref);
    PyObject *cls = NULL;
    PyObject *fields_set = NULL;
    int has_defaults = 0;
    if (!PyArg_ParseTuple(args, "OO|p", &cls, &fields_set, &has_defaults)) return NULL;
    if (!PyType_Check(cls)) {
        PyErr_SetString(PyExc_TypeError, "cls must be a type");
        return NULL;
    }
    allocfunc alloc = (allocfunc)PyType_GetSlot((PyTypeObject *)cls, Py_tp_alloc);
    if (!alloc) {
        PyErr_SetString(PyExc_TypeError, "cls has no tp_alloc");
        return NULL;
    }
    if (resolve_descr(cls, st->str_dict, &self->descr_dict, &self->set_dict) < 0 ||
        resolve_descr(cls, st->str_fields_set, &self->descr_fields_set, &self->set_fields_set) < 0 ||
        resolve_descr(cls, st->str_extra, &self->descr_extra, &self->set_extra) < 0 ||
        resolve_descr(cls, st->str_private, &self->descr_private, &self->set_private) < 0) {
        PyErr_SetString(PyExc_RuntimeError, "failed to resolve Pydantic slot descriptors");
        return NULL;
    }
    Py_XDECREF(self->pydantic_cls);
    Py_XDECREF(self->pydantic_fields_set);
    Py_INCREF(cls);
    Py_INCREF(fields_set);
    self->pydantic_cls = cls;
    self->pydantic_alloc = alloc;
    self->pydantic_fields_set = fields_set;
    self->pydantic_has_defaults = has_defaults ? 1 : 0;
    Py_RETURN_NONE;
}

static PyObject *Schema_try_validate_pydantic(PyObject *self_obj, PyObject *arg) {
    SchemaObject *self = (SchemaObject *)self_obj;
    ModuleState *st = PyModule_GetState(self->module_ref);
    if (!self->pydantic_cls || !PyDict_CheckExact(arg)) {
        self->fallbacks++;
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }
    PyObject *validated = za_schema_validate(
        self->module_ref,
        self->nodes, self->node_count,
        self->children, self->children_count,
        self->fields, self->fields_count,
        self->root_idx, arg
    );
    if (!validated) return NULL;
    if (validated == st->guard_fallback) {
        self->fallbacks++;
        return validated;
    }

    PyObject *inst = self->pydantic_alloc((PyTypeObject *)self->pydantic_cls, 0);
    if (!inst) {
        Py_DECREF(validated);
        return NULL;
    }
    PyObject *fset = NULL;
    if (self->pydantic_has_defaults) {
        fset = PySet_New(NULL);
        if (!fset) { Py_DECREF(validated); Py_DECREF(inst); return NULL; }
        for (size_t i = 0; i < self->fields_count; i++) {
            if (PyDict_GetItem(arg, self->fields[i].name) != NULL) {
                if (PySet_Add(fset, self->fields[i].name) < 0) {
                    Py_DECREF(fset); Py_DECREF(validated); Py_DECREF(inst); return NULL;
                }
            }
        }
    } else {
        fset = PySet_New(self->pydantic_fields_set);
        if (!fset) { Py_DECREF(validated); Py_DECREF(inst); return NULL; }
    }

    int rc = self->set_dict(self->descr_dict, inst, validated);
    if (rc == 0) rc = self->set_fields_set(self->descr_fields_set, inst, fset);
    if (rc == 0) rc = self->set_extra(self->descr_extra, inst, Py_None);
    if (rc == 0) rc = self->set_private(self->descr_private, inst, Py_None);
    Py_DECREF(validated);
    Py_DECREF(fset);
    if (rc < 0) {
        Py_DECREF(inst);
        return NULL;
    }
    self->hits++;
    return inst;
}

static PyObject *Schema_stats(PyObject *self_obj, PyObject *Py_UNUSED(ignored)) {
    SchemaObject *self = (SchemaObject *)self_obj;
    return Py_BuildValue("(KK)", (unsigned long long)self->hits, (unsigned long long)self->fallbacks);
}

static PyObject *Schema_try_validate_batch(PyObject *self_obj, PyObject *arg) {
    SchemaObject *self = (SchemaObject *)self_obj;
    return za_schema_validate_batch(
        self->module_ref,
        self->nodes, self->node_count,
        self->children, self->children_count,
        self->fields, self->fields_count,
        self->root_idx, arg
    );
}

static PyMethodDef Schema_methods[] = {
    {"try_check", Schema_try_check, METH_O, "Zero-copy validation check; returns True or GUARD_FALLBACK."},
    {"try_validate", Schema_try_validate, METH_O, "Validate object against compiled runtime schema."},
    {"try_validate_batch", Schema_try_validate_batch, METH_O, "Validate list of objects in one native call."},
    {"bind_pydantic", Schema_bind_pydantic, METH_VARARGS, "Bind flat Pydantic v2 model class for C-level slot construction."},
    {"try_validate_pydantic", Schema_try_validate_pydantic, METH_O, "Validate dict in Zig and construct bound Pydantic v2 model in C."},
    {"stats", Schema_stats, METH_NOARGS, "Return (hits, fallbacks) tuple."},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot Schema_slots[] = {
    {Py_tp_dealloc, Schema_dealloc},
    {Py_tp_methods, Schema_methods},
    {0, NULL}
};

static PyType_Spec Schema_spec = {
    .name = "_epona_core.Schema",
    .basicsize = sizeof(SchemaObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = Schema_slots,
};

/* =========================================================================
 * LazyRecord Type (Generalized Deferred Materialization Proxy)
 * ========================================================================= */

static void LazyRecord_dealloc(PyObject *self_obj) {
    LazyRecordObject *self = (LazyRecordObject *)self_obj;
    if (self->cache && self->schema) {
        for (size_t i = 0; i < self->schema->field_count; i++) {
            Py_XDECREF(self->cache[i]);
        }
        free(self->cache);
    }
    free(self->offsets);
    free(self->lengths);
    Py_XDECREF(self->raw_bytes);
    Py_XDECREF((PyObject *)self->schema);
    PyTypeObject *tp = Py_TYPE(self_obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(self_obj);
    Py_DECREF(tp);
}

static Py_ssize_t LazyRecord_len(PyObject *self_obj) {
    LazyRecordObject *self = (LazyRecordObject *)self_obj;
    return (Py_ssize_t)self->schema->field_count;
}

static PyObject *LazyRecord_get_by_idx(LazyRecordObject *self, size_t idx) {
    if (!self->cache[idx]) {
        PyObject *val = za_bin_decode_field_at(
            self->schema->module_ref,
            self->schema->fields[idx],
            self->data_ptr,
            self->data_len,
            self->offsets[idx]
        );
        if (!val) return NULL;
        self->cache[idx] = val;
    }
    Py_INCREF(self->cache[idx]);
    return self->cache[idx];
}

static PyObject *LazyRecord_subscript(PyObject *self_obj, PyObject *key) {
    LazyRecordObject *self = (LazyRecordObject *)self_obj;
    BinarySchemaObject *sc = self->schema;
    if (PyLong_CheckExact(key)) {
        Py_ssize_t idx = PyLong_AsSsize_t(key);
        if (idx < 0) idx += (Py_ssize_t)sc->field_count;
        if (idx < 0 || (size_t)idx >= sc->field_count) {
            PyErr_SetString(PyExc_IndexError, "field index out of range");
            return NULL;
        }
        return LazyRecord_get_by_idx(self, (size_t)idx);
    }
    if (PyUnicode_Check(key)) {
        /* Fast interned pointer check first, then string compare fallback */
        for (size_t i = 0; i < sc->field_count; i++) {
            if (sc->names[i] == key || PyUnicode_Compare(sc->names[i], key) == 0) {
                return LazyRecord_get_by_idx(self, i);
            }
        }
    }
    PyErr_SetObject(PyExc_KeyError, key);
    return NULL;
}

static PyObject *LazyRecord_materialize(PyObject *self_obj, PyObject *Py_UNUSED(ignored)) {
    LazyRecordObject *self = (LazyRecordObject *)self_obj;
    BinarySchemaObject *sc = self->schema;
    PyObject *d = PyDict_New();
    if (!d) return NULL;
    for (size_t i = 0; i < sc->field_count; i++) {
        PyObject *v = LazyRecord_get_by_idx(self, i);
        if (!v) { Py_DECREF(d); return NULL; }
        int rc = PyDict_SetItem(d, sc->names[i], v);
        Py_DECREF(v);
        if (rc < 0) { Py_DECREF(d); return NULL; }
    }
    return d;
}

static PyMethodDef LazyRecord_methods[] = {
    {"materialize", LazyRecord_materialize, METH_NOARGS, "Materialize all fields into a dict."},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot LazyRecord_slots[] = {
    {Py_tp_dealloc, LazyRecord_dealloc},
    {Py_tp_methods, LazyRecord_methods},
    {Py_mp_length, LazyRecord_len},
    {Py_mp_subscript, LazyRecord_subscript},
    {0, NULL}
};

static PyType_Spec LazyRecord_spec = {
    .name = "_epona_core.LazyRecord",
    .basicsize = sizeof(LazyRecordObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = LazyRecord_slots,
};

/* =========================================================================
 * BinarySchema Type (Tier 2 Generalized Binary Protocol Descriptor)
 * ========================================================================= */

static void BinarySchema_dealloc(PyObject *self_obj) {
    BinarySchemaObject *self = (BinarySchemaObject *)self_obj;
    if (self->names) {
        for (size_t i = 0; i < self->field_count; i++) Py_XDECREF(self->names[i]);
        free(self->names);
    }
    free(self->fields);
    Py_XDECREF(self->module_ref);
    PyTypeObject *tp = Py_TYPE(self_obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(self_obj);
    Py_DECREF(tp);
}

static PyObject *BinarySchema_try_decode_dict(PyObject *self_obj, PyObject *arg) {
    BinarySchemaObject *self = (BinarySchemaObject *)self_obj;
    return za_bin_decode(self->module_ref, self->fields, self->field_count, self->names, self->exact_len, 1, arg);
}

static PyObject *BinarySchema_try_decode_tuple(PyObject *self_obj, PyObject *arg) {
    BinarySchemaObject *self = (BinarySchemaObject *)self_obj;
    return za_bin_decode(self->module_ref, self->fields, self->field_count, self->names, self->exact_len, 0, arg);
}

static PyObject *BinarySchema_try_decode_lazy(PyObject *self_obj, PyObject *arg) {
    BinarySchemaObject *self = (BinarySchemaObject *)self_obj;
    PyObject *raw_bytes = NULL;
    if (PyBytes_CheckExact(arg)) {
        Py_INCREF(arg);
        raw_bytes = arg;
    } else {
        Py_buffer view;
        if (PyObject_GetBuffer(arg, &view, PyBUF_SIMPLE) < 0) {
            PyErr_Clear();
            return za_return_fallback(self->module_ref);
        }
        raw_bytes = PyBytes_FromStringAndSize((const char *)view.buf, view.len);
        PyBuffer_Release(&view);
        if (!raw_bytes) return NULL;
    }

    char *dptr = NULL;
    Py_ssize_t dlen = 0;
    if (PyBytes_AsStringAndSize(raw_bytes, &dptr, &dlen) < 0) {
        Py_DECREF(raw_bytes);
        return NULL;
    }

    size_t n = self->field_count;
    uint32_t *offsets = n > 0 ? (uint32_t *)calloc(n, sizeof(uint32_t)) : NULL;
    uint32_t *lengths = n > 0 ? (uint32_t *)calloc(n, sizeof(uint32_t)) : NULL;
    if (n > 0 && (!offsets || !lengths)) {
        free(offsets); free(lengths); Py_DECREF(raw_bytes);
        return PyErr_NoMemory();
    }
    if (!za_bin_scan_lazy(self->fields, n, self->exact_len, (const uint8_t *)dptr, (size_t)dlen, offsets, lengths)) {
        free(offsets); free(lengths); Py_DECREF(raw_bytes);
        return za_return_fallback(self->module_ref);
    }

    ModuleState *st = PyModule_GetState(self->module_ref);
    LazyRecordObject *rec = (LazyRecordObject *)st->lazy_record_alloc(st->lazy_record_type, 0);
    if (!rec) {
        free(offsets); free(lengths); Py_DECREF(raw_bytes);
        return NULL;
    }
    Py_INCREF((PyObject *)self);
    rec->schema = self;
    rec->raw_bytes = raw_bytes;
    rec->data_ptr = (const uint8_t *)dptr;
    rec->data_len = (size_t)dlen;
    rec->offsets = offsets;
    rec->lengths = lengths;
    rec->cache = n > 0 ? (PyObject **)calloc(n, sizeof(PyObject *)) : NULL;
    if (n > 0 && !rec->cache) {
        Py_DECREF(rec);
        return PyErr_NoMemory();
    }
    return (PyObject *)rec;
}

static PyObject *BinarySchema_try_batch_sum_field(PyObject *self_obj, PyObject *args) {
    BinarySchemaObject *self = (BinarySchemaObject *)self_obj;
    PyObject *list_obj = NULL;
    Py_ssize_t field_idx = 0;
    if (!PyArg_ParseTuple(args, "On", &list_obj, &field_idx)) return NULL;
    if (field_idx < 0 || (size_t)field_idx >= self->field_count) {
        return za_return_fallback(self->module_ref);
    }
    return za_bin_batch_sum_field(
        self->module_ref, self->fields, self->field_count,
        self->exact_len, (size_t)field_idx, list_obj
    );
}

static PyMethodDef BinarySchema_methods[] = {
    {"try_decode_dict", BinarySchema_try_decode_dict, METH_O, "Decode binary frame to dict."},
    {"try_decode_tuple", BinarySchema_try_decode_tuple, METH_O, "Decode binary frame to tuple."},
    {"try_decode_lazy", BinarySchema_try_decode_lazy, METH_O, "Validate binary frame into LazyRecord."},
    {"try_batch_sum_field", BinarySchema_try_batch_sum_field, METH_VARARGS, "Fused zero-object sum of one numeric field over list of binary frames."},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot BinarySchema_slots[] = {
    {Py_tp_dealloc, BinarySchema_dealloc},
    {Py_tp_methods, BinarySchema_methods},
    {0, NULL}
};

static PyType_Spec BinarySchema_spec = {
    .name = "_epona_core.BinarySchema",
    .basicsize = sizeof(BinarySchemaObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = BinarySchema_slots,
};

/* =========================================================================
 * Module-level constructors & kernel entrypoints
 * ========================================================================= */

#define MAX_SCHEMA_NODES 65536
#define MAX_SCHEMA_CHILDREN 262144
#define MAX_SCHEMA_FIELDS 65536
#define MAX_SCHEMA_DEPTH_C 32
#define MAX_BIN_FIELDS 4096

static int validate_schema_dfs(const SchemaObject *obj, uint32_t idx, int16_t *memo, int *err_kind) {
    if (memo[idx] == -2) {
        *err_kind = 1; /* cycle */
        return -1;
    }
    if (memo[idx] >= 0) {
        return memo[idx];
    }
    memo[idx] = -2;
    const SchemaNode *nd = &obj->nodes[idx];
    int max_sub = 0;
    int sub = 0;
    switch (nd->kind) {
        case 7:  /* list_ */
        case 11: /* optional_ */
            sub = validate_schema_dfs(obj, nd->child_start, memo, err_kind);
            if (sub < 0) return -1;
            max_sub = sub + 1;
            break;
        case 9: /* dict_ */
            sub = validate_schema_dfs(obj, nd->child_start, memo, err_kind);
            if (sub < 0) return -1;
            if (sub + 1 > max_sub) max_sub = sub + 1;
            sub = validate_schema_dfs(obj, nd->child_count, memo, err_kind);
            if (sub < 0) return -1;
            if (sub + 1 > max_sub) max_sub = sub + 1;
            break;
        case 8:  /* tuple_ */
        case 12: /* union_ */
            for (uint32_t i = 0; i < nd->child_count; i++) {
                uint32_t cidx = obj->children[(size_t)nd->child_start + i];
                sub = validate_schema_dfs(obj, cidx, memo, err_kind);
                if (sub < 0) return -1;
                if (sub + 1 > max_sub) max_sub = sub + 1;
            }
            break;
        case 10: /* struct_ */
            for (uint32_t i = 0; i < nd->child_count; i++) {
                uint32_t fidx = obj->fields[(size_t)nd->child_start + i].node_idx;
                sub = validate_schema_dfs(obj, fidx, memo, err_kind);
                if (sub < 0) return -1;
                if (sub + 1 > max_sub) max_sub = sub + 1;
            }
            break;
        default:
            max_sub = 0;
            break;
    }
    if (max_sub >= MAX_SCHEMA_DEPTH_C) {
        *err_kind = 2; /* depth */
        return -1;
    }
    memo[idx] = (int16_t)max_sub;
    return max_sub;
}

static PyObject *py_compile_schema(PyObject *module, PyObject *args) {
    PyObject *nodes_seq_in = NULL;
    PyObject *children_seq_in = NULL;
    PyObject *fields_seq_in = NULL;
    unsigned int root_idx = 0;
    if (!PyArg_ParseTuple(args, "OOOI", &nodes_seq_in, &children_seq_in, &fields_seq_in, &root_idx)) {
        return NULL;
    }
    PyObject *nodes_seq = PySequence_Fast(nodes_seq_in, "nodes must be a sequence");
    PyObject *children_seq = PySequence_Fast(children_seq_in, "children must be a sequence");
    PyObject *fields_seq = PySequence_Fast(fields_seq_in, "fields must be a sequence");
    if (!nodes_seq || !children_seq || !fields_seq) {
        Py_XDECREF(nodes_seq); Py_XDECREF(children_seq); Py_XDECREF(fields_seq);
        return NULL;
    }
    Py_ssize_t nn = PySequence_Size(nodes_seq);
    Py_ssize_t nc = PySequence_Size(children_seq);
    Py_ssize_t nf = PySequence_Size(fields_seq);

    if (nn <= 0 || nn > MAX_SCHEMA_NODES || nc < 0 || nc > MAX_SCHEMA_CHILDREN ||
        nf < 0 || nf > MAX_SCHEMA_FIELDS) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
        PyErr_SetString(PyExc_ValueError, "invalid schema arena dimensions");
        return NULL;
    }
    if ((size_t)root_idx >= (size_t)nn) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
        PyErr_SetString(PyExc_ValueError, "schema root_idx out of bounds");
        return NULL;
    }

    ModuleState *st = PyModule_GetState(module);
    SchemaObject *obj = (SchemaObject *)st->schema_alloc(st->schema_type, 0);
    if (!obj) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
        return NULL;
    }
    Py_INCREF(module);
    obj->module_ref = module;
    obj->node_count = (size_t)nn;
    obj->children_count = (size_t)nc;
    obj->fields_count = (size_t)nf;
    obj->root_idx = root_idx;
    obj->nodes = (SchemaNode *)calloc((size_t)nn, sizeof(SchemaNode));
    obj->children = nc > 0 ? (uint32_t *)calloc((size_t)nc, sizeof(uint32_t)) : NULL;
    obj->fields = nf > 0 ? (StructField *)calloc((size_t)nf, sizeof(StructField)) : NULL;
    if (!obj->nodes || (nc > 0 && !obj->children) || (nf > 0 && !obj->fields)) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
        Py_DECREF(obj);
        return PyErr_NoMemory();
    }

    for (Py_ssize_t i = 0; i < nn; i++) {
        PyObject *item = PySequence_GetItem(nodes_seq, i);
        unsigned int kind = 0, flags = 0, cstart = 0, ccount = 0;
        long long min_i = 0, max_i = -1;
        double min_f = 0.0, max_f = 0.0;
        if (!item || !PyArg_ParseTuple(item, "IILLddII", &kind, &flags, &min_i, &max_i, &min_f, &max_f, &cstart, &ccount)) {
            Py_XDECREF(item); Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
            Py_DECREF(obj);
            return NULL;
        }
        Py_DECREF(item);
        if (kind > 12) {
            Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "invalid schema node kind");
            return NULL;
        }
        int valid = 1;
        switch (kind) {
            case 0: /* any */
            case 3: /* bool_ */
            case 5: /* bytes_ */
            case 6: /* none_ */
                if (flags != 0 || cstart != 0 || ccount != 0) valid = 0;
                break;
            case 1: /* int_ */
                if ((flags & ~3u) != 0 || cstart != 0 || ccount != 0) valid = 0;
                break;
            case 2: /* float_ */
            case 4: /* str_ */
                if ((flags & ~7u) != 0 || cstart != 0 || ccount != 0) valid = 0;
                break;
            case 7:  /* list_ */
            case 11: /* optional_ */
                if (flags != 0 || ccount != 0 || (size_t)cstart >= (size_t)nn) valid = 0;
                break;
            case 9: /* dict_ */
                if (flags != 0 || (size_t)cstart >= (size_t)nn || (size_t)ccount >= (size_t)nn) valid = 0;
                break;
            case 8:  /* tuple_ */
            case 12: /* union_ */
                if (flags != 0 || (uint64_t)cstart + (uint64_t)ccount > (uint64_t)nc) valid = 0;
                break;
            case 10: /* struct_ */
                if (flags > 2u || (uint64_t)cstart + (uint64_t)ccount > (uint64_t)nf) valid = 0;
                break;
            default:
                valid = 0;
                break;
        }
        if (!valid) {
            Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "invalid schema node flags or child/field bounds");
            return NULL;
        }
        obj->nodes[i].kind = (uint8_t)kind;
        obj->nodes[i].flags = (uint32_t)flags;
        obj->nodes[i].min_i = (int64_t)min_i;
        obj->nodes[i].max_i = (int64_t)max_i;
        obj->nodes[i].min_f = min_f;
        obj->nodes[i].max_f = max_f;
        obj->nodes[i].child_start = cstart;
        obj->nodes[i].child_count = ccount;
    }

    for (Py_ssize_t i = 0; i < nc; i++) {
        PyObject *item = PySequence_GetItem(children_seq, i);
        if (!item) { Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj); return NULL; }
        unsigned long long v = PyLong_AsUnsignedLongLong(item);
        Py_DECREF(item);
        if (PyErr_Occurred()) { Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj); return NULL; }
        if (v >= (unsigned long long)nn) {
            Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "schema child node index out of bounds");
            return NULL;
        }
        obj->children[i] = (uint32_t)v;
    }

    for (Py_ssize_t i = 0; i < nf; i++) {
        PyObject *item = PySequence_GetItem(fields_seq, i);
        PyObject *name_obj = NULL;
        unsigned int node_idx = 0;
        int required = 1;
        PyObject *default_val = NULL;
        int has_default = 0;
        if (!item || !PyArg_ParseTuple(item, "UIpOp", &name_obj, &node_idx, &required, &default_val, &has_default)) {
            Py_XDECREF(item); Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
            Py_DECREF(obj);
            return NULL;
        }
        if (!PyUnicode_CheckExact(name_obj)) {
            Py_DECREF(item); Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
            Py_DECREF(obj);
            PyErr_SetString(PyExc_TypeError, "schema field name must be exact str");
            return NULL;
        }
        if ((size_t)node_idx >= (size_t)nn) {
            Py_DECREF(item); Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
            Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "schema field node_idx out of bounds");
            return NULL;
        }
        Py_INCREF(name_obj);
        PyUnicode_InternInPlace(&name_obj);
        obj->fields[i].name = name_obj;
        obj->fields[i].node_idx = node_idx;
        obj->fields[i].required = required ? 1 : 0;
        if (has_default) {
            Py_INCREF(default_val);
            obj->fields[i].default_val = default_val;
        } else {
            obj->fields[i].default_val = NULL;
        }
        Py_DECREF(item);
    }

    /* Validate DAG acyclicity and depth bound from root before publishing arena */
    int16_t *memo = (int16_t *)malloc((size_t)nn * sizeof(int16_t));
    if (!memo) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj);
        return PyErr_NoMemory();
    }
    for (Py_ssize_t i = 0; i < nn; i++) memo[i] = -1;
    int err_kind = 0;
    int depth_res = validate_schema_dfs(obj, root_idx, memo, &err_kind);
    free(memo);
    if (depth_res < 0) {
        Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq); Py_DECREF(obj);
        PyErr_SetString(PyExc_ValueError,
                        err_kind == 1 ? "cyclic schema descriptor is not supported"
                                      : "schema descriptor exceeds maximum depth");
        return NULL;
    }

    Py_DECREF(nodes_seq); Py_DECREF(children_seq); Py_DECREF(fields_seq);
    return (PyObject *)obj;
}

static PyObject *py_compile_binary_schema(PyObject *module, PyObject *args) {
    PyObject *specs_in = NULL;
    PyObject *names_in = NULL;
    int exact_len = 1;
    if (!PyArg_ParseTuple(args, "OO|p", &specs_in, &names_in, &exact_len)) return NULL;
    PyObject *specs = PySequence_Fast(specs_in, "field_specs must be a sequence");
    PyObject *names = PySequence_Fast(names_in, "field_names must be a sequence");
    if (!specs || !names) { Py_XDECREF(specs); Py_XDECREF(names); return NULL; }
    Py_ssize_t n = PySequence_Size(specs);
    if (n != PySequence_Size(names)) {
        Py_DECREF(specs); Py_DECREF(names);
        PyErr_SetString(PyExc_ValueError, "field_specs and field_names length mismatch");
        return NULL;
    }
    if (n < 0 || n > MAX_BIN_FIELDS) {
        Py_DECREF(specs); Py_DECREF(names);
        PyErr_SetString(PyExc_ValueError, "binary schema exceeds maximum field count");
        return NULL;
    }

    ModuleState *st = PyModule_GetState(module);
    BinarySchemaObject *obj = (BinarySchemaObject *)st->bin_schema_alloc(st->bin_schema_type, 0);
    if (!obj) { Py_DECREF(specs); Py_DECREF(names); return NULL; }
    Py_INCREF(module);
    obj->module_ref = module;
    obj->field_count = (size_t)n;
    obj->exact_len = exact_len ? 1 : 0;
    obj->fields = n > 0 ? (BinFieldDesc *)calloc((size_t)n, sizeof(BinFieldDesc)) : NULL;
    obj->names = n > 0 ? (PyObject **)calloc((size_t)n, sizeof(PyObject *)) : NULL;
    if (n > 0 && (!obj->fields || !obj->names)) {
        Py_DECREF(specs); Py_DECREF(names); Py_DECREF(obj);
        return PyErr_NoMemory();
    }

    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *sp = PySequence_GetItem(specs, i);
        unsigned int kind = 0, param = 0;
        if (!sp || !PyArg_ParseTuple(sp, "II", &kind, &param)) {
            Py_XDECREF(sp); Py_DECREF(specs); Py_DECREF(names); Py_DECREF(obj);
            return NULL;
        }
        Py_DECREF(sp);
        if (kind > 24) {
            Py_DECREF(specs); Py_DECREF(names); Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "invalid binary field kind");
            return NULL;
        }
        if (param > UINT16_MAX || (kind != 19 && param != 0)) {
            Py_DECREF(specs); Py_DECREF(names); Py_DECREF(obj);
            PyErr_SetString(PyExc_ValueError, "invalid binary field param");
            return NULL;
        }
        obj->fields[i].kind = (uint8_t)kind;
        obj->fields[i].param = (uint16_t)param;

        PyObject *nm = PySequence_GetItem(names, i);
        if (!nm || !PyUnicode_CheckExact(nm)) {
            Py_XDECREF(nm); Py_DECREF(specs); Py_DECREF(names); Py_DECREF(obj);
            PyErr_SetString(PyExc_TypeError, "field names must be exact strings");
            return NULL;
        }
        PyUnicode_InternInPlace(&nm);
        obj->names[i] = nm;
    }

    Py_DECREF(specs); Py_DECREF(names);
    return (PyObject *)obj;
}

static PyObject *py_try_unhex(PyObject *m, PyObject *args) {
    PyObject *arg = NULL; int allow_0x = 1;
    if (!PyArg_ParseTuple(args, "O|p", &arg, &allow_0x)) return NULL;
    return za_try_unhex(m, arg, allow_0x);
}

static PyObject *py_try_count_byte(PyObject *m, PyObject *args) {
    PyObject *arg = NULL; int needle = 0;
    if (!PyArg_ParseTuple(args, "Oi", &arg, &needle)) return NULL;
    return za_try_count_byte(m, arg, needle);
}

static PyObject *py_try_xor_bytes(PyObject *m, PyObject *args) {
    PyObject *d = NULL, *k = NULL;
    if (!PyArg_ParseTuple(args, "OO", &d, &k)) return NULL;
    return za_try_xor_bytes(m, d, k);
}

static PyObject *py_try_dot_list(PyObject *m, PyObject *args) {
    PyObject *a = NULL, *b = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &b)) return NULL;
    return za_try_dot_list(m, a, b);
}

static PyObject *py_try_fused_filter_affine_sum(PyObject *m, PyObject *args) {
    PyObject *xs = NULL; int cmp_op = 0; double thr = 0.0, sc = 1.0, bi = 0.0;
    if (!PyArg_ParseTuple(args, "Oiddd", &xs, &cmp_op, &thr, &sc, &bi)) return NULL;
    return za_try_fused_filter_affine_sum(m, xs, cmp_op, thr, sc, bi);
}

static PyObject *py_try_fused_filter_affine_sum_i64(PyObject *m, PyObject *args) {
    PyObject *xs = NULL; int cmp_op = 0; long long thr = 0, sc = 1, bi = 0, mv = 1;
    if (!PyArg_ParseTuple(args, "OiLLL|L", &xs, &cmp_op, &thr, &sc, &bi, &mv)) return NULL;
    return za_try_fused_filter_affine_sum_i64(m, xs, cmp_op, thr, sc, bi, mv);
}

static PyObject *py_try_affine_map_f64(PyObject *m, PyObject *args) {
    PyObject *xs = NULL; double sc = 1.0, bi = 0.0;
    if (!PyArg_ParseTuple(args, "Odd", &xs, &sc, &bi)) return NULL;
    return za_try_affine_map_f64(m, xs, sc, bi);
}

static PyObject *py_try_mean_var_f64(PyObject *m, PyObject *args) {
    PyObject *xs = NULL; int ddof = 0;
    if (!PyArg_ParseTuple(args, "O|i", &xs, &ddof)) return NULL;
    return za_try_mean_var_f64(m, xs, ddof);
}

static PyObject *py_try_buffer_dot_f64(PyObject *m, PyObject *args) {
    PyObject *a = NULL, *b = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &b)) return NULL;
    return za_try_buffer_dot_f64(m, a, b);
}

static PyObject *py_try_parallel_unhex_batch(PyObject *m, PyObject *args) {
    PyObject *lst = NULL; int nthreads = 0;
    if (!PyArg_ParseTuple(args, "O|i", &lst, &nthreads)) return NULL;
    return za_try_parallel_unhex_batch(m, lst, nthreads);
}

static PyObject *py_validate_ascii_str(PyObject *m, PyObject *args) {
    PyObject *arg = NULL; int emit_verified = 1;
    if (!PyArg_ParseTuple(args, "O|p", &arg, &emit_verified)) return NULL;
    return za_validate_ascii_str(m, arg, emit_verified);
}

static PyObject *py_schema_filter_sum_f64(PyObject *m, PyObject *args) {
    PyObject *lst = NULL, *fk = NULL, *sk = NULL; int op = 0; double thr = 0.0;
    if (!PyArg_ParseTuple(args, "OOidO", &lst, &fk, &op, &thr, &sk)) return NULL;
    return za_schema_filter_sum_f64(m, lst, fk, op, thr, sk);
}

static PyObject *py_try_sum_i64_seq(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; long long init_v = 0;
    if (!PyArg_ParseTuple(args, "O|L", &seq, &init_v)) return NULL;
    return za_try_sum_i64_seq(m, seq, (int64_t)init_v);
}

static PyObject *py_try_affine_range_sum(PyObject *m, PyObject *args) {
    PyObject *plan = PyTuple_GetItem(args, 0);
    if (plan == NULL) return NULL;
    Py_ssize_t operand_count = PyTuple_CheckExact(plan) ? PyTuple_Size(plan) : 0;
    if (operand_count != 6 && operand_count != 7) {
        PyErr_SetString(PyExc_TypeError, "expected six affine range operands and an optional divisor");
        return NULL;
    }
    PyObject *operands[7] = {NULL};
    for (Py_ssize_t i = 0; i < operand_count; ++i) {
        PyObject *operand = PyTuple_GetItem(plan, i);
        if (PyTuple_CheckExact(operand)) {
            PyObject *index = PyTuple_GetItem(operand, 0);
            if (index == NULL) return NULL;
            Py_ssize_t arg_count = PyTuple_Size(args) - 1;
            Py_ssize_t offset = PyLong_AsSsize_t(index);
            if (offset == -1 && PyErr_Occurred()) return NULL;
            if (offset < 0 || offset >= arg_count) {
                PyErr_SetString(PyExc_IndexError, "affine range argument index out of range");
                return NULL;
            }
            operand = PyTuple_GetItem(args, offset + 1);
        }
        operands[i] = operand;
    }
    return za_try_affine_range_sum(m, operands[0], operands[1], operands[2],
                                   operands[3], operands[4], operands[5], operands[6]);
}

static PyObject *py_try_sum_f64_loop(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; double init_v = 0.0;
    if (!PyArg_ParseTuple(args, "O|d", &seq, &init_v)) return NULL;
    return za_try_sum_f64_loop(m, seq, init_v);
}

static PyObject *py_try_dot_i64_loop(PyObject *m, PyObject *args) {
    PyObject *xs = NULL, *ys = NULL; long long init_v = 0;
    if (!PyArg_ParseTuple(args, "OO|L", &xs, &ys, &init_v)) return NULL;
    return za_try_dot_i64_loop(m, xs, ys, (int64_t)init_v);
}

static PyObject *py_try_dot_f64_loop(PyObject *m, PyObject *args) {
    PyObject *xs = NULL, *ys = NULL; double init_v = 0.0;
    if (!PyArg_ParseTuple(args, "OO|d", &xs, &ys, &init_v)) return NULL;
    return za_try_dot_f64_loop(m, xs, ys, init_v);
}

static PyObject *py_try_first_index_cmp_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; int cmp_op = 0; long long thr = 0, start_v = 0, def_v = -1;
    if (!PyArg_ParseTuple(args, "OiLLL", &seq, &cmp_op, &thr, &start_v, &def_v)) return NULL;
    return za_try_first_index_cmp_i64(m, seq, cmp_op, (int64_t)thr, (int64_t)start_v, (int64_t)def_v);
}

static PyObject *py_try_count_cmp_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; int cmp_op = 0; long long thr = 0, init_v = 0, step_v = 1;
    if (!PyArg_ParseTuple(args, "OiLLL", &seq, &cmp_op, &thr, &init_v, &step_v)) return NULL;
    return za_try_count_cmp_i64(m, seq, cmp_op, (int64_t)thr, (int64_t)init_v, (int64_t)step_v);
}

static PyObject *py_try_count_cmp_f64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; int cmp_op = 0; double thr = 0.0; long long init_v = 0, step_v = 1;
    if (!PyArg_ParseTuple(args, "OidLL", &seq, &cmp_op, &thr, &init_v, &step_v)) return NULL;
    return za_try_count_cmp_f64(m, seq, cmp_op, thr, (int64_t)init_v, (int64_t)step_v);
}

static PyObject *py_try_minmax_i64_seq(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; int is_max = 0;
    if (!PyArg_ParseTuple(args, "Op", &seq, &is_max)) return NULL;
    return za_try_minmax_i64_seq(m, seq, is_max);
}

static PyObject *py_try_minmax_f64_seq(PyObject *m, PyObject *args) {
    PyObject *seq = NULL; int is_max = 0;
    if (!PyArg_ParseTuple(args, "Op", &seq, &is_max)) return NULL;
    return za_try_minmax_f64_seq(m, seq, is_max);
}

static PyObject *py_try_count_byte_exact(PyObject *m, PyObject *args) {
    PyObject *data = NULL, *needle = NULL; long long init_v = 0;
    if (!PyArg_ParseTuple(args, "OO|L", &data, &needle, &init_v)) return NULL;
    return za_try_count_byte_exact(m, data, needle, (int64_t)init_v);
}

/* =========================================================================
 * Direct C-ABI ZigNativeFn Wrappers (zero PyObject_Vectorcall dispatch!)
 * ========================================================================= */
static PyObject *g_core_module_ref = NULL;

static inline PyObject *abi_finish(PyObject *res, int *guard_failed) {
    if (res != NULL && g_core_module_ref != NULL) {
        ModuleState *st = PyModule_GetState(g_core_module_ref);
        if (st && res == st->guard_fallback) {
            Py_DECREF(res);
            *guard_failed = 1;
            return NULL;
        }
    }
    return res;
}

static PyObject *abi_sum_i64_seq_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_sum_i64_seq(g_core_module_ref, args[0], 0), guard_failed);
}

static PyObject *abi_range_sum_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_range_sum_0(g_core_module_ref, args[0]), guard_failed);
}

static PyObject *abi_sum_f64_loop_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_sum_f64_loop(g_core_module_ref, args[0], 0.0), guard_failed);
}

static PyObject *abi_dot_i64_loop_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 2 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_dot_i64_loop(g_core_module_ref, args[0], args[1], 0), guard_failed);
}

static PyObject *abi_dot_f64_loop_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 2 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_dot_f64_loop(g_core_module_ref, args[0], args[1], 0.0), guard_failed);
}

static PyObject *abi_min_i64_seq(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_minmax_i64_seq(g_core_module_ref, args[0], 0), guard_failed);
}

static PyObject *abi_max_i64_seq(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_minmax_i64_seq(g_core_module_ref, args[0], 1), guard_failed);
}

static PyObject *abi_min_f64_seq(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_minmax_f64_seq(g_core_module_ref, args[0], 0), guard_failed);
}

static PyObject *abi_max_f64_seq(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_minmax_f64_seq(g_core_module_ref, args[0], 1), guard_failed);
}

static PyObject *abi_count_byte_0(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 2 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_count_byte_exact(g_core_module_ref, args[0], args[1], 0), guard_failed);
}

static PyObject *abi_byte_freq(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_byte_freq(g_core_module_ref, args[0]), guard_failed);
}

typedef PyObject *(*ZaCtxNativeFn)(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
);

typedef struct {
    ZaCtxNativeFn fn;
    const void *ctx;
} ZaCtxKernel;

typedef struct {
    ZaCtxKernel header;
    ZaAffinePlan plan;
} ZaAffineCapsule;

static PyObject *abi_eval_affine_plan(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (!g_core_module_ref || ctx == NULL) {
        *guard_failed = 1;
        return NULL;
    }
    return abi_finish(
        za_try_affine_plan(g_core_module_ref, (const ZaAffinePlan *)ctx, args, nargs),
        guard_failed
    );
}

static void release_ctx_kernel_capsule(PyObject *cap) {
    void *ptr = PyCapsule_GetPointer(cap, "epona.ctx_native_fn");
    free(ptr);
    PyObject *ctx = (PyObject *)PyCapsule_GetContext(cap);
    Py_XDECREF(ctx);
}

typedef struct {
    ZaCtxKernel header;
    int64_t needle;
} ZaLiteralByteCount;

static PyObject *abi_count_byte_literal(const void *ctx, PyObject *const *args,
                                       Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref ||
            (!PyBytes_CheckExact(args[0]) && !PyByteArray_CheckExact(args[0]))) {
        *guard_failed = 1;
        return NULL;
    }
    const int64_t needle = *(const int64_t *)ctx;
    return abi_finish(za_try_count_byte_i64(g_core_module_ref, args[0], needle, 0), guard_failed);
}

static PyObject *py_make_literal_byte_count_kernel(PyObject *m, PyObject *arg) {
    if (!PyLong_CheckExact(arg)) Py_RETURN_NONE;
    int overflow = 0;
    long long needle = PyLong_AsLongLongAndOverflow(arg, &overflow);
    if (PyErr_Occurred()) return NULL;
    if (overflow) Py_RETURN_NONE;

    ZaLiteralByteCount *obj = malloc(sizeof(*obj));
    if (!obj) return PyErr_NoMemory();
    obj->needle = (int64_t)needle;
    obj->header.fn = abi_count_byte_literal;
    obj->header.ctx = &obj->needle;
    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) {
        free(obj);
        return NULL;
    }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
}

typedef struct {
    ZaCtxKernel header;
    int kind;   /* 0=prefix_scan, 1=range_queries, 2=monoid, 3=groupby, 4=filter_map, 5=zip_affine */
    int op;     /* op or cmp_op */
    int64_t p0; /* scale / a */
    int64_t p1; /* bias / b */
    int64_t p2; /* thresh / bias */
} ZaScanRelCtx;

static PyObject *abi_scan_rel_dispatch(const void *ctx_ptr, PyObject *const *args,
                                       Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (!g_core_module_ref) {
        *guard_failed = 1;
        return NULL;
    }
    const ZaScanRelCtx *c = (const ZaScanRelCtx *)ctx_ptr;
    PyObject *res = NULL;
    switch (c->kind) {
        case 0:
            if (nargs != 1) { *guard_failed = 1; return NULL; }
            res = za_prefix_scan_i64(g_core_module_ref, args[0], c->op);
            break;
        case 1:
            if (nargs != 2) { *guard_failed = 1; return NULL; }
            res = za_range_queries_i64(g_core_module_ref, args[0], args[1], c->op);
            break;
        case 2:
            if (nargs != 1) { *guard_failed = 1; return NULL; }
            res = za_monoid_reduce_i64(g_core_module_ref, args[0], c->op);
            break;
        case 3:
            if (nargs != 1) { *guard_failed = 1; return NULL; }
            res = za_groupby_i64(g_core_module_ref, args[0], c->op);
            break;
        case 4:
            if (nargs != 1) { *guard_failed = 1; return NULL; }
            res = za_fused_filter_map_i64(g_core_module_ref, args[0], c->p0, c->p1, c->op, c->p2);
            break;
        case 5:
            if (nargs != 2) { *guard_failed = 1; return NULL; }
            res = za_fused_zip_affine_i64(g_core_module_ref, args[0], args[1], c->p0, c->p1, c->p2);
            break;
        default:
            *guard_failed = 1;
            return NULL;
    }
    return abi_finish(res, guard_failed);
}

static PyObject *make_scan_rel_capsule(PyObject *m, int kind, int op, int64_t p0, int64_t p1, int64_t p2) {
    ZaScanRelCtx *obj = (ZaScanRelCtx *)malloc(sizeof(*obj));
    if (!obj) return PyErr_NoMemory();
    obj->header.fn = abi_scan_rel_dispatch;
    obj->header.ctx = obj;
    obj->kind = kind;
    obj->op = op;
    obj->p0 = p0;
    obj->p1 = p1;
    obj->p2 = p2;
    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) {
        free(obj);
        return NULL;
    }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
}

static PyObject *py_make_scan_rel_kernel(PyObject *m, PyObject *args) {
    int kind = 0, op = 0;
    long long p0 = 0, p1 = 0, p2 = 0;
    if (!PyArg_ParseTuple(args, "ii|LLL:make_scan_rel_kernel", &kind, &op, &p0, &p1, &p2)) return NULL;
    return make_scan_rel_capsule(m, kind, op, (int64_t)p0, (int64_t)p1, (int64_t)p2);
}

static PyObject *py_prefix_scan_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "Oi:_prefix_scan_i64", &seq, &op)) return NULL;
    return za_prefix_scan_i64(m, seq, op);
}

static PyObject *py_range_queries_i64(PyObject *m, PyObject *args) {
    PyObject *xs = NULL, *qs = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "OOi:_range_queries_i64", &xs, &qs, &op)) return NULL;
    return za_range_queries_i64(m, xs, qs, op);
}

static PyObject *py_monoid_reduce_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "Oi:_monoid_reduce_i64", &seq, &op)) return NULL;
    return za_monoid_reduce_i64(m, seq, op);
}

static PyObject *py_groupby_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "Oi:_groupby_i64", &seq, &op)) return NULL;
    return za_groupby_i64(m, seq, op);
}

static PyObject *py_fused_filter_map_i64(PyObject *m, PyObject *args) {
    PyObject *seq = NULL;
    long long scale = 1, bias = 0, thresh = 0;
    int cmp_op = 0;
    if (!PyArg_ParseTuple(args, "OLLiL:_fused_filter_map_i64", &seq, &scale, &bias, &cmp_op, &thresh)) return NULL;
    return za_fused_filter_map_i64(m, seq, (int64_t)scale, (int64_t)bias, cmp_op, (int64_t)thresh);
}

static PyObject *py_fused_zip_affine_i64(PyObject *m, PyObject *args) {
    PyObject *xs = NULL, *ys = NULL;
    long long a = 1, b = 1, bias = 0;
    if (!PyArg_ParseTuple(args, "OOLLL:_fused_zip_affine_i64", &xs, &ys, &a, &b, &bias)) return NULL;
    return za_fused_zip_affine_i64(m, xs, ys, (int64_t)a, (int64_t)b, (int64_t)bias);
}

static PyObject *py_make_affine_kernel(PyObject *m, PyObject *plan_obj) {
    if (!PyTuple_CheckExact(plan_obj)) {
        PyErr_SetString(PyExc_TypeError, "plan must be a tuple");
        return NULL;
    }
    Py_ssize_t count = PyTuple_Size(plan_obj);
    if (count != 6 && count != 7) {
        PyErr_SetString(PyExc_ValueError, "plan must have 6 or 7 elements");
        return NULL;
    }
    ZaAffinePlan plan;
    memset(&plan, 0, sizeof(plan));
    for (int i = 0; i < 7; i++) {
        plan.arg_idx[i] = -1;
    }
    plan.has_divisor = (count == 7) ? 1 : 0;
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *item = PyTuple_GetItem(plan_obj, i);
        if (PyTuple_CheckExact(item)) {
            if (PyTuple_Size(item) != 1) {
                Py_RETURN_NONE;
            }
            PyObject *idx_obj = PyTuple_GetItem(item, 0);
            if (!PyLong_CheckExact(idx_obj)) {
                Py_RETURN_NONE;
            }
            long idx = PyLong_AsLong(idx_obj);
            if ((idx == -1 && PyErr_Occurred()) || idx < 0 || idx > 7) {
                PyErr_Clear();
                Py_RETURN_NONE;
            }
            plan.arg_idx[i] = (int8_t)idx;
        } else if (PyLong_CheckExact(item)) {
            int ov = 0;
            long long v = PyLong_AsLongLongAndOverflow(item, &ov);
            if (ov != 0 || (v == -1 && PyErr_Occurred())) {
                if (PyErr_Occurred()) PyErr_Clear();
                Py_RETURN_NONE;
            }
            plan.lit[i] = (int64_t)v;
        } else {
            Py_RETURN_NONE;
        }
    }

    ZaAffineCapsule *obj = (ZaAffineCapsule *)malloc(sizeof(ZaAffineCapsule));
    if (!obj) {
        return PyErr_NoMemory();
    }
    obj->plan = plan;
    obj->header.fn = abi_eval_affine_plan;
    obj->header.ctx = &obj->plan;

    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) {
        free(obj);
        return NULL;
    }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
}

typedef struct {
    ZaCtxKernel header;
    ZaPolyPlan plan;
} ZaPolyCapsule;

static PyObject *abi_eval_poly_plan(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (!g_core_module_ref || ctx == NULL) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_poly_plan(g_core_module_ref, (const ZaPolyPlan *)ctx, args, nargs), guard_failed);
}

static int parse_plan_operand(PyObject *item, int8_t *out_idx, int64_t *out_lit) {
    if (PyTuple_CheckExact(item)) {
        if (PyTuple_Size(item) != 1) return 0;
        PyObject *idx_obj = PyTuple_GetItem(item, 0);
        if (!PyLong_CheckExact(idx_obj)) return 0;
        long idx = PyLong_AsLong(idx_obj);
        if ((idx == -1 && PyErr_Occurred()) || idx < 0 || idx > 7) {
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }
        *out_idx = (int8_t)idx;
        *out_lit = 0;
        return 1;
    }
    if (PyLong_CheckExact(item)) {
        int ov = 0;
        long long v = PyLong_AsLongLongAndOverflow(item, &ov);
        if (ov != 0 || (v == -1 && PyErr_Occurred())) {
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }
        *out_idx = -1;
        *out_lit = (int64_t)v;
        return 1;
    }
    return 0;
}

static PyObject *py_make_poly_kernel(PyObject *m, PyObject *plan_obj) {
    if (!PyTuple_CheckExact(plan_obj) || PyTuple_Size(plan_obj) != 8) {
        PyErr_SetString(PyExc_ValueError, "poly plan must be an 8-tuple");
        return NULL;
    }
    ZaPolyPlan plan;
    memset(&plan, 0, sizeof(plan));
    for (Py_ssize_t i = 0; i < 8; i++) {
        if (!parse_plan_operand(PyTuple_GetItem(plan_obj, i), &plan.arg_idx[i], &plan.lit[i])) {
            Py_RETURN_NONE;
        }
    }
    ZaPolyCapsule *obj = (ZaPolyCapsule *)malloc(sizeof(ZaPolyCapsule));
    if (!obj) return PyErr_NoMemory();
    obj->plan = plan;
    obj->header.fn = abi_eval_poly_plan;
    obj->header.ctx = &obj->plan;
    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) { free(obj); return NULL; }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) { Py_DECREF(m); Py_DECREF(cap); return NULL; }
    return cap;
}

typedef struct {
    ZaCtxKernel header;
    ZaRecurrencePlan plan;
} ZaRecurrenceCapsule;

static PyObject *abi_eval_recurrence_plan(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (!g_core_module_ref || ctx == NULL) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_recurrence2_plan(g_core_module_ref, (const ZaRecurrencePlan *)ctx, args, nargs), guard_failed);
}

static PyObject *py_make_recurrence_kernel(PyObject *m, PyObject *args) {
    PyObject *plan_obj = NULL;
    int return_b = 0;
    if (!PyArg_ParseTuple(args, "O|p", &plan_obj, &return_b)) return NULL;
    if (!PyTuple_CheckExact(plan_obj)) {
        PyErr_SetString(PyExc_TypeError, "recurrence plan must be a tuple");
        return NULL;
    }
    Py_ssize_t cnt = PyTuple_Size(plan_obj);
    if (cnt != 7 && cnt != 8) {
        PyErr_SetString(PyExc_ValueError, "recurrence plan must have 7 or 8 elements");
        return NULL;
    }
    ZaRecurrencePlan plan;
    memset(&plan, 0, sizeof(plan));
    for (int i = 0; i < 8; i++) plan.arg_idx[i] = -1;
    plan.has_mod = (cnt == 8) ? 1 : 0;
    plan.return_b = return_b ? 1 : 0;
    for (Py_ssize_t i = 0; i < cnt; i++) {
        if (!parse_plan_operand(PyTuple_GetItem(plan_obj, i), &plan.arg_idx[i], &plan.lit[i])) {
            Py_RETURN_NONE;
        }
    }
    ZaRecurrenceCapsule *obj = (ZaRecurrenceCapsule *)malloc(sizeof(ZaRecurrenceCapsule));
    if (!obj) return PyErr_NoMemory();
    obj->plan = plan;
    obj->header.fn = abi_eval_recurrence_plan;
    obj->header.ctx = &obj->plan;
    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) { free(obj); return NULL; }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) { Py_DECREF(m); Py_DECREF(cap); return NULL; }
    return cap;
}

/* =========================================================================
 * Exact Integer Convolution & Correlation (Zig NTT / Direct / Karatsuba)
 * ========================================================================= */

#define CONV_FLAG_STRIP_TRAILING      1
#define CONV_FLAG_EMPTY_RETURNS_EMPTY 2
#define CONV_FLAG_HAS_LEN_ARG         4
#define CONV_FLAG_STRIP_LEADING       8

typedef struct {
    uint8_t mode;
    uint8_t flags;
    uint8_t algo;
    uint8_t variant;
} ZaConvolvePlan;

typedef struct {
    ZaCtxKernel header;
    ZaConvolvePlan plan;
} ZaConvolveCapsule;

static PyObject *za_box_i256_limbs(PyObject *module, const uint64_t limbs[4]) {
    if (limbs[1] == 0 && limbs[2] == 0 && limbs[3] == 0 && limbs[0] <= (uint64_t)INT64_MAX) {
        return PyLong_FromLongLong((long long)limbs[0]);
    }
    if (limbs[1] == UINT64_MAX && limbs[2] == UINT64_MAX && limbs[3] == UINT64_MAX &&
        (int64_t)limbs[0] < 0) {
        return PyLong_FromLongLong((long long)(int64_t)limbs[0]);
    }
    int is_neg = (limbs[3] >> 63) != 0;
    uint64_t mag[4];
    if (is_neg) {
        uint64_t carry = 1;
        for (int i = 0; i < 4; i++) {
            uint64_t inv = ~limbs[i];
            mag[i] = inv + carry;
            carry = (mag[i] < inv) ? 1 : 0;
        }
    } else {
        for (int i = 0; i < 4; i++) mag[i] = limbs[i];
    }
    uint64_t be[4];
    size_t cnt = 0;
    for (int i = 3; i >= 0; i--) {
        if (cnt > 0 || mag[i] != 0) be[cnt++] = mag[i];
    }
    if (cnt == 0) return PyLong_FromLong(0);
    PyObject *pos = za_long_from_limbs(module, be, cnt);
    if (!pos || !is_neg) return pos;
    PyObject *neg = PyNumber_Negative(pos);
    Py_DECREF(pos);
    return neg;
}

static int za_unbox_seq_i64(PyObject *seq, int64_t *buf, Py_ssize_t n, int is_list) {
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = is_list ? PyList_GetItem(seq, i) : PyTuple_GetItem(seq, i);
        if (!item || !PyLong_CheckExact(item)) return 0;
        int overflow = 0;
        long long v = PyLong_AsLongLongAndOverflow(item, &overflow);
        if (overflow != 0 || (v == -1 && PyErr_Occurred())) {
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }
        buf[i] = (int64_t)v;
    }
    return 1;
}

static PyObject *za_eval_convolve_core(
    PyObject *module,
    PyObject *a_obj,
    PyObject *b_obj,
    Py_ssize_t explicit_out_len,
    const ZaConvolvePlan *plan
) {
    int a_list = PyList_CheckExact(a_obj);
    int b_list = PyList_CheckExact(b_obj);
    if ((!a_list && !PyTuple_CheckExact(a_obj)) || (!b_list && !PyTuple_CheckExact(b_obj))) {
        return za_return_fallback(module);
    }
    Py_ssize_t na = a_list ? PyList_Size(a_obj) : PyTuple_Size(a_obj);
    Py_ssize_t nb = b_list ? PyList_Size(b_obj) : PyTuple_Size(b_obj);
    if (na < 0 || nb < 0) {
        if (PyErr_Occurred()) PyErr_Clear();
        return za_return_fallback(module);
    }
    if (na == 0 || nb == 0) {
        if (plan->flags & CONV_FLAG_EMPTY_RETURNS_EMPTY) return PyList_New(0);
        return za_return_fallback(module);
    }
    if (na > (1 << 21) || nb > (1 << 21)) {
        return za_return_fallback(module);
    }
    Py_ssize_t out_len = (explicit_out_len >= 0) ? explicit_out_len : (na + nb - 1);
    if (out_len <= 0 || out_len > (1 << 22)) {
        return za_return_fallback(module);
    }

    int64_t stack_a[256], stack_b[256];
    int64_t *a_buf = (na <= 256) ? stack_a : (int64_t *)PyMem_Malloc((size_t)na * sizeof(int64_t));
    int64_t *b_buf = (nb <= 256) ? stack_b : (int64_t *)PyMem_Malloc((size_t)nb * sizeof(int64_t));
    if (!a_buf || !b_buf) {
        if (a_buf && a_buf != stack_a) PyMem_Free(a_buf);
        if (b_buf && b_buf != stack_b) PyMem_Free(b_buf);
        return za_return_fallback(module);
    }

    if (!za_unbox_seq_i64(a_obj, a_buf, na, a_list) ||
        !za_unbox_seq_i64(b_obj, b_buf, nb, b_list)) {
        if (a_buf != stack_a) PyMem_Free(a_buf);
        if (b_buf != stack_b) PyMem_Free(b_buf);
        return za_return_fallback(module);
    }

    int64_t stack_out[512];
    int64_t *out_i64 = (out_len <= 512)
        ? stack_out
        : (int64_t *)PyMem_Malloc((size_t)out_len * sizeof(int64_t));
    if (!out_i64) {
        if (a_buf != stack_a) PyMem_Free(a_buf);
        if (b_buf != stack_b) PyMem_Free(b_buf);
        return za_return_fallback(module);
    }

    uint8_t nprimes = 0;
    int rc = za_convolve_i64_fast(
        a_buf, (size_t)na, b_buf, (size_t)nb,
        out_i64, (size_t)out_len,
        plan->mode, plan->algo, plan->variant, &nprimes
    );

    PyObject *result = NULL;
    if (rc >= 1) {
        Py_ssize_t start = 0, end = out_len;
        if (plan->flags & CONV_FLAG_STRIP_TRAILING) {
            while (end > 1 && out_i64[end - 1] == 0) end--;
        } else if (plan->flags & CONV_FLAG_STRIP_LEADING) {
            while (start < end && out_i64[start] == 0) start++;
        }
        Py_ssize_t actual = end - start;
        result = PyList_New(actual);
        if (result) {
            for (Py_ssize_t i = 0; i < actual; i++) {
                PyObject *v = PyLong_FromLongLong((long long)out_i64[start + i]);
                if (!v) { Py_DECREF(result); result = NULL; break; }
                PyList_SetItem(result, i, v);
            }
        }
    } else if (rc == 0) {
        /* Output exceeds signed i64: use exact i256 multi-prime limb path */
        uint64_t *limbs = (uint64_t *)PyMem_Malloc((size_t)out_len * 4 * sizeof(uint64_t));
        if (limbs) {
            int rc2 = za_convolve_i64_to_i256_limbs(
                a_buf, (size_t)na, b_buf, (size_t)nb,
                limbs, (size_t)out_len,
                plan->mode, plan->algo, plan->variant, &nprimes
            );
            if (rc2 >= 1) {
                Py_ssize_t start = 0, end = out_len;
                if (plan->flags & CONV_FLAG_STRIP_TRAILING) {
                    while (end > 1) {
                        const uint64_t *l = limbs + (size_t)(end - 1) * 4;
                        if (l[0] | l[1] | l[2] | l[3]) break;
                        end--;
                    }
                } else if (plan->flags & CONV_FLAG_STRIP_LEADING) {
                    while (start < end) {
                        const uint64_t *l = limbs + (size_t)start * 4;
                        if (l[0] | l[1] | l[2] | l[3]) break;
                        start++;
                    }
                }
                Py_ssize_t actual = end - start;
                result = PyList_New(actual);
                if (result) {
                    for (Py_ssize_t i = 0; i < actual; i++) {
                        PyObject *v = za_box_i256_limbs(module, limbs + (size_t)(start + i) * 4);
                        if (!v) { Py_DECREF(result); result = NULL; break; }
                        PyList_SetItem(result, i, v);
                    }
                }
            }
            PyMem_Free(limbs);
        }
    }

    if (out_i64 != stack_out) PyMem_Free(out_i64);
    if (a_buf != stack_a) PyMem_Free(a_buf);
    if (b_buf != stack_b) PyMem_Free(b_buf);
    if (result) return result;
    if (PyErr_Occurred()) {
        if (!PyErr_ExceptionMatches(PyExc_MemoryError)) return NULL;
        PyErr_Clear();
    }
    return za_return_fallback(module);
}

static PyObject *abi_eval_convolve_plan(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (!g_core_module_ref || ctx == NULL) { *guard_failed = 1; return NULL; }
    const ZaConvolvePlan *plan = (const ZaConvolvePlan *)ctx;
    Py_ssize_t explicit_out_len = -1;
    if (plan->flags & CONV_FLAG_HAS_LEN_ARG) {
        if (nargs != 3 || !PyLong_CheckExact(args[2])) { *guard_failed = 1; return NULL; }
        int ov = 0;
        long long v = PyLong_AsLongLongAndOverflow(args[2], &ov);
        if (ov != 0 || v <= 0 || v > (1 << 22)) {
            if (PyErr_Occurred()) PyErr_Clear();
            *guard_failed = 1;
            return NULL;
        }
        explicit_out_len = (Py_ssize_t)v;
    } else if (nargs != 2) {
        *guard_failed = 1;
        return NULL;
    }
    return abi_finish(
        za_eval_convolve_core(g_core_module_ref, args[0], args[1], explicit_out_len, plan),
        guard_failed
    );
}

static PyObject *py_make_convolve_kernel(PyObject *m, PyObject *args) {
    int mode = 0, flags = 0, algo = 0, variant = 5;
    if (!PyArg_ParseTuple(args, "ii|ii:make_convolve_kernel", &mode, &flags, &algo, &variant)) {
        return NULL;
    }
    if (mode < 0 || mode > 2 || algo < 0 || algo > 5 || variant < 0 || variant > 5) {
        PyErr_SetString(PyExc_ValueError, "invalid convolution kernel parameters");
        return NULL;
    }
    ZaConvolveCapsule *obj = (ZaConvolveCapsule *)malloc(sizeof(ZaConvolveCapsule));
    if (!obj) return PyErr_NoMemory();
    obj->plan.mode = (uint8_t)mode;
    obj->plan.flags = (uint8_t)flags;
    obj->plan.algo = (uint8_t)algo;
    obj->plan.variant = (uint8_t)variant;
    obj->header.fn = abi_eval_convolve_plan;
    obj->header.ctx = &obj->plan;
    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_ctx_kernel_capsule);
    if (!cap) { free(obj); return NULL; }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) { Py_DECREF(m); Py_DECREF(cap); return NULL; }
    return cap;
}

static PyObject *py_convolve_exact(PyObject *m, PyObject *args) {
    PyObject *a_obj, *b_obj;
    int mode = 0, algo = 0, variant = 5, flags = 0;
    Py_ssize_t out_len = -1;
    if (!PyArg_ParseTuple(args, "OO|iniii:_convolve_exact", &a_obj, &b_obj, &mode, &out_len,
                          &algo, &variant, &flags)) {
        return NULL;
    }
    if (mode < 0 || mode > 2 || algo < 0 || algo > 5 || variant < 0 || variant > 5) {
        return za_return_fallback(m);
    }
    ZaConvolvePlan plan = { (uint8_t)mode, (uint8_t)flags, (uint8_t)algo, (uint8_t)variant };
    return za_eval_convolve_core(m, a_obj, b_obj, out_len, &plan);
}

#include "partial.h"
extern int za_vm_prefix(const void *, const uint64_t *, uint64_t *);

typedef struct {
    union {
        ZaCtxKernel header;
        EponaPrefix prefix;
    };
    ZaVmProgram prog;
    ZaVmInst *owned_code;
    uint64_t *owned_consts;
} ZaVmCapsule;

static void release_vm_kernel_capsule(PyObject *cap) {
    ZaVmCapsule *obj = (ZaVmCapsule *)PyCapsule_GetPointer(cap, PyCapsule_GetName(cap));
    if (obj) {
        free(obj->owned_code);
        free(obj->owned_consts);
        free(obj);
    }
    PyObject *ctx = (PyObject *)PyCapsule_GetContext(cap);
    Py_XDECREF(ctx);
}

static const char *validate_vm_program(
    const ZaVmInst *code,
    uint32_t inst_count,
    uint32_t const_count,
    const uint8_t *param_kinds,
    const uint8_t *param_slots,
    uint8_t nparams,
    uint8_t nslots,
    uint8_t nregs,
    uint8_t nfresh,
    uint8_t ret_kind,
    uint8_t ret_tuple_len,
    uint32_t entry_pc
) {
    if (inst_count == 0 || entry_pc >= inst_count) {
        return "VM entry_pc out of bounds";
    }
    /* Threaded dispatch fetches code[pc] after every non-terminating op,
     * so require a trailing OP_DEOPT (57) sentinel at code[inst_count - 1]. */
    if (code[inst_count - 1].op != 57) {
        return "VM bytecode must end with OP_DEOPT sentinel";
    }
    if (ret_kind > 11) {
        return "invalid VM return kind";
    }
    if ((ret_kind == 7 || ret_kind == 8) && nfresh == 0) {
        return "list return requires nfresh > 0";
    }
    for (uint8_t pi = 0; pi < nparams; pi++) {
        if (param_kinds[pi] > 14) {
            return "invalid VM parameter kind";
        }
        if (param_slots[pi] >= nslots) {
            return "VM param_slot out of bounds";
        }
    }
    for (uint32_t i = 0; i < inst_count; i++) {
        const ZaVmInst ins = code[i];
        switch (ins.op) {
            case 1: /* OP_CONST */
                if (ins.dst >= nregs || ins.imm < 0 || (uint32_t)ins.imm >= const_count)
                    return "OP_CONST operand out of bounds";
                break;
            case 2: /* OP_LOAD_SLOT */
                if (ins.dst >= nregs || ins.a >= nslots)
                    return "OP_LOAD_SLOT operand out of bounds";
                break;
            case 3: /* OP_STORE_SLOT */
                if (ins.dst >= nslots || ins.a >= nregs)
                    return "OP_STORE_SLOT operand out of bounds";
                break;
            case 4: case 5: case 6: case 7: case 8: case 9:
            case 21: case 22: case 23: case 37: case 38: case 50:
                if (ins.dst >= nregs || ins.a >= nregs)
                    return "unary VM op register out of bounds";
                break;
            case 10: case 11: case 12: case 13: case 14: case 15:
            case 16: case 17: case 18: case 19: case 20:
            case 24: case 25:
            case 30: case 31: case 32: case 33: case 34: case 35: case 36:
            case 39: case 40:
            case 45: case 46: case 47: case 48: case 49: case 51:
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs)
                    return "binary VM op register out of bounds";
                break;
            case 55: /* OP_JMP */
                if (ins.imm < 0 || (uint32_t)ins.imm >= inst_count)
                    return "OP_JMP target out of bounds";
                break;
            case 56: /* OP_BR */
                if (ins.a >= nregs || ins.imm < 0 || (uint32_t)ins.imm >= inst_count)
                    return "OP_BR operand out of bounds";
                break;
            case 57: /* OP_DEOPT */
            case 60: /* OP_RET_TUP */
                break;
            case 58: /* OP_RET */
                if (ins.a >= nregs)
                    return "OP_RET register out of bounds";
                break;
            case 59: /* OP_SET_RET_TUP */
                if (ins.dst >= ret_tuple_len || ins.a >= nregs)
                    return "OP_SET_RET_TUP operand out of bounds";
                break;
            case 65: { /* OP_RANGE_INIT */
                uint32_t stop_s = (uint32_t)(ins.imm & 0xFF);
                uint32_t step_s = (uint32_t)((ins.imm >> 8) & 0xFF);
                uint32_t step_r = (uint32_t)((ins.imm >> 16) & 0xFF);
                if (ins.dst >= nslots || ins.a >= nregs || ins.b >= nregs ||
                    stop_s >= nslots || step_s >= nslots || step_r >= nregs)
                    return "OP_RANGE_INIT operand out of bounds";
                break;
            }
            case 66: /* OP_RANGE_HAS_NEXT */
                if (ins.dst >= nregs || ins.a >= nslots || ins.b >= nslots ||
                    ins.imm < 0 || (uint32_t)ins.imm >= nslots)
                    return "OP_RANGE_HAS_NEXT operand out of bounds";
                break;
            case 67: /* OP_RANGE_NEXT */
            case 68: /* OP_SEQ_HAS_NEXT */
                if (ins.dst >= nregs || ins.a >= nslots || ins.b >= nslots)
                    return "range/seq next operand out of bounds";
                break;
            case 69: /* OP_SEQ_LEN */
            case 72: /* OP_SEQ_SUM_I64 */
            case 73: /* OP_SEQ_SUM_F64 */
                if (ins.dst >= nregs || ins.a >= nregs)
                    return "seq unary operand out of bounds";
                break;
            case 70: /* OP_SEQ_GET */
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs)
                    return "OP_SEQ_GET operand out of bounds";
                break;
            case 71: { /* OP_SEQ_NEXT */
                uint32_t cond_r = (uint32_t)(ins.imm & 0xFF);
                if (ins.dst >= nregs || ins.a >= nslots || ins.b >= nregs || cond_r >= nregs)
                    return "OP_SEQ_NEXT operand out of bounds";
                break;
            }
            case 74: /* OP_ENUM_NEXT_CNT */
                if (ins.dst >= nregs || ins.a >= nslots || ins.b >= nregs)
                    return "OP_ENUM_NEXT_CNT operand out of bounds";
                break;
            case 75: /* OP_RECORD_LENGTH */
                if (ins.dst >= nregs || ins.a >= nregs || ins.imm <= 0 || ins.imm > 64)
                    return "OP_RECORD_LENGTH operand out of bounds";
                break;
            case 76: /* OP_RECORD_FIELD */
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nregs || (ins.imm & 255) >= nregs)
                    return "OP_RECORD_FIELD operand out of bounds";
                break;
            case 80: /* OP_FLIST_NEW */
                if (ins.dst >= nfresh)
                    return "OP_FLIST_NEW fresh id out of bounds";
                break;
            case 81: /* OP_FLIST_REPEAT */
                if (ins.dst >= nfresh || ins.a >= nregs || ins.b >= nregs)
                    return "OP_FLIST_REPEAT operand out of bounds";
                break;
            case 82: /* OP_FLIST_APPEND */
                if (ins.dst >= nfresh || ins.a >= nregs)
                    return "OP_FLIST_APPEND operand out of bounds";
                break;
            case 83: /* OP_FLIST_ALIAS */
                if (ins.dst >= nfresh || ins.a >= nfresh)
                    return "OP_FLIST_ALIAS fresh id out of bounds";
                break;
            case 84: /* OP_FLIST_LEN */
            case 88: /* OP_FLIST_MAT */
            case 89: /* OP_FLIST_SUM_I64 */
            case 90: /* OP_FLIST_SUM_F64 */
                if (ins.dst >= nregs || ins.a >= nfresh)
                    return "flist query operand out of bounds";
                break;
            case 85: /* OP_FLIST_GET */
                if (ins.dst >= nregs || ins.a >= nfresh || ins.b >= nregs)
                    return "OP_FLIST_GET operand out of bounds";
                break;
            case 86: /* OP_FLIST_SET */
                if (ins.dst >= nfresh || ins.a >= nregs || ins.b >= nregs)
                    return "OP_FLIST_SET operand out of bounds";
                break;
            case 87: /* OP_FLIST_NEXT */
                if (ins.dst >= nregs || ins.a >= nslots || ins.b >= nfresh ||
                    ins.imm < 0 || (uint32_t)ins.imm >= nregs)
                    return "OP_FLIST_NEXT operand out of bounds";
                break;
            case 91: /* OP_FLIST_RANGE */
                if (ins.dst >= nfresh || ins.a >= nregs || ins.b >= nregs ||
                    ins.imm < 0 || (uint32_t)ins.imm >= nregs)
                    return "OP_FLIST_RANGE operand out of bounds";
                break;
            case 92: /* OP_FLIST_COPY */
                if (ins.dst >= nfresh || ins.a >= nfresh)
                    return "OP_FLIST_COPY fresh id out of bounds";
                break;
            case 93: /* OP_FLIST_REV_PREFIX */
                if (ins.dst >= nfresh || ins.a >= nregs || ins.b >= nregs)
                    return "OP_FLIST_REV_PREFIX operand out of bounds";
                break;
            case 94: /* OP_FLIST_POP */
                if (ins.dst >= nregs || ins.a >= nfresh || ins.b >= nregs)
                    return "OP_FLIST_POP operand out of bounds";
                break;
            case 95: /* OP_SET_CALL_ARG */
                if (ins.dst >= 8 || ins.a >= nregs)
                    return "OP_SET_CALL_ARG operand out of bounds";
                break;
            case 96: /* OP_SELF_CALL */
                if (ins.dst >= nregs || ins.a > 8 || ins.a != nparams || nfresh > 0)
                    return "OP_SELF_CALL operand out of bounds";
                break;
            case 97: /* OP_FLIST_INSERT */
                if (ins.dst >= nfresh || ins.a >= nregs || ins.b >= nregs)
                    return "OP_FLIST_INSERT operand out of bounds";
                break;
            case 98: /* OP_UNPACK_TUP2 */
                if (ins.dst >= nregs || ins.a >= nregs || ins.b >= nparams)
                    return "OP_UNPACK_TUP2 operand out of bounds";
                break;
            default:
                return "unknown VM opcode";
        }
    }
    return NULL;
}

extern PyObject *za_vm_prepared_map(const ZaVmProgram *, PyObject *, int);

static PyObject *py_set_rows_layout(PyObject *m, PyObject *capsule) {
    (void)m;
    const EponaSetRows *rows = PyCapsule_GetPointer(capsule, EPONA_SET_ROWS_CAPSULE);
    if (!rows) return NULL;
    const void *data = rows->dense ? (const void *)rows->dense : (const void *)rows->ids;
    size_t size = rows->dense ? rows->rows * rows->words * sizeof(*rows->dense)
                              : rows->members * sizeof(*rows->ids);
    PyObject *offsets = PyBytes_FromStringAndSize((const char *)rows->offsets,
        (Py_ssize_t)((rows->rows + 1) * sizeof(*rows->offsets)));
    if (!offsets) return NULL;
    PyObject *bits = PyBytes_FromStringAndSize(data, (Py_ssize_t)size);
    if (!bits) {
        Py_DECREF(offsets);
        return NULL;
    }
    return Py_BuildValue("(nnnNN)", (Py_ssize_t)rows->universe, (Py_ssize_t)rows->rows,
                         (Py_ssize_t)rows->words, offsets, bits);
}

static PyObject *py_vm_prepared_map(PyObject *m, PyObject *args) {
    PyObject *capsule, *sequence;
    int reuse;
    if (!PyArg_ParseTuple(args, "OOp", &capsule, &sequence, &reuse))
        return NULL;
    if (!PyCapsule_IsValid(capsule, "epona.ctx_native_fn") ||
        PyCapsule_GetDestructor(capsule) != release_vm_kernel_capsule) {
        PyErr_SetString(PyExc_TypeError, "expected an Epona VM capsule");
        return NULL;
    }
    const ZaVmCapsule *vm = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!vm)
        return NULL;
    PyObject *result = za_vm_prepared_map(&vm->prog, sequence, reuse);
    if (result) {
        ModuleState *state = PyModule_GetState(m);
        state->prepared_batches++;
        state->prepared_rows += (uint64_t)PyList_Size(result);
    }
    if (!result && !PyErr_Occurred()) {
        ModuleState *state = PyModule_GetState(m);
        return Py_NewRef(state->guard_fallback);
    }
    return result;
}

static PyObject *py_prepared_counts(PyObject *m, PyObject *unused) {
    ModuleState *state = PyModule_GetState(m);
    return Py_BuildValue("(KK)", (unsigned long long)state->prepared_batches,
                         (unsigned long long)state->prepared_rows);
}

static PyObject *py_make_vm_kernel(PyObject *m, PyObject *args) {
    PyObject *code_bytes = NULL;
    PyObject *consts_bytes = NULL;
    PyObject *param_kinds_b = NULL;
    PyObject *param_slots_b = NULL;
    PyObject *fresh_kinds_b = NULL;
    PyObject *ret_tuple_kinds_b = NULL;
    unsigned int nslots = 0, nregs = 0, ret_kind = 0, entry_pc = 0, resume_byte = 0;
    int stream_inputs = 0, is_recursive = 0, can_release_gil = 0, shared_slots = 0;
    if (!PyArg_ParseTuple(
            args, "OOOOOOIIIIppp|pI",
            &code_bytes, &consts_bytes, &param_kinds_b, &param_slots_b,
            &fresh_kinds_b, &ret_tuple_kinds_b,
            &nslots, &nregs, &ret_kind, &entry_pc,
            &stream_inputs, &is_recursive, &can_release_gil, &shared_slots, &resume_byte)) {
        return NULL;
    }
    if (!PyBytes_CheckExact(code_bytes) || !PyBytes_CheckExact(consts_bytes) ||
        !PyBytes_CheckExact(param_kinds_b) || !PyBytes_CheckExact(param_slots_b) ||
        !PyBytes_CheckExact(fresh_kinds_b) || !PyBytes_CheckExact(ret_tuple_kinds_b)) {
        PyErr_SetString(PyExc_TypeError, "VM program blobs must be exact bytes");
        return NULL;
    }
    char *cptr = NULL, *kptr = NULL, *pkptr = NULL, *psptr = NULL, *fkptr = NULL, *rtptr = NULL;
    Py_ssize_t clen = 0, klen = 0, pklen = 0, pslen = 0, fklen = 0, rtlen = 0;
    if (PyBytes_AsStringAndSize(code_bytes, &cptr, &clen) < 0 ||
        PyBytes_AsStringAndSize(consts_bytes, &kptr, &klen) < 0 ||
        PyBytes_AsStringAndSize(param_kinds_b, &pkptr, &pklen) < 0 ||
        PyBytes_AsStringAndSize(param_slots_b, &psptr, &pslen) < 0 ||
        PyBytes_AsStringAndSize(fresh_kinds_b, &fkptr, &fklen) < 0 ||
        PyBytes_AsStringAndSize(ret_tuple_kinds_b, &rtptr, &rtlen) < 0) {
        return NULL;
    }
    if (clen <= 0 || (clen % (Py_ssize_t)sizeof(ZaVmInst)) != 0 ||
        (klen % (Py_ssize_t)sizeof(uint64_t)) != 0 ||
        pklen != pslen || pklen < 0 || pklen > 8 ||
        fklen < 0 || fklen > 16 || rtlen < 0 || rtlen > (resume_byte ? EPONA_PREFIX_OUTPUTS : 8) ||
        nslots > 64 || nregs > 255 || (shared_slots && nslots > nregs)) {
        PyErr_SetString(PyExc_ValueError, "invalid VM program dimensions");
        return NULL;
    }
    uint32_t inst_count = (uint32_t)(clen / (Py_ssize_t)sizeof(ZaVmInst));
    uint32_t const_count = (uint32_t)(klen / (Py_ssize_t)sizeof(uint64_t));

    const char *verr = validate_vm_program(
        (const ZaVmInst *)cptr,
        inst_count,
        const_count,
        (const uint8_t *)pkptr,
        (const uint8_t *)psptr,
        (uint8_t)pklen,
        (uint8_t)nslots,
        (uint8_t)nregs,
        (uint8_t)fklen,
        (uint8_t)ret_kind,
        (uint8_t)rtlen,
        entry_pc
    );
    if (verr != NULL) {
        PyErr_SetString(PyExc_ValueError, verr);
        return NULL;
    }

    if (resume_byte) {
        /* A prefix writes raw words into caller-owned storage. Its verifier
         * admits no sequence, allocation, call, jump or early return. */
        const ZaVmInst *ops = (const ZaVmInst *)cptr;
        if (!rtlen || !pklen || fklen || is_recursive || entry_pc || ret_kind != 11 ||
            inst_count < 2 || ops[inst_count - 2].op != 60) goto bad_prefix;
        for (Py_ssize_t i = 0; i < pklen; i++) if (pkptr[i] != 2) goto bad_prefix;
        for (Py_ssize_t i = 0; i < rtlen; i++) if (rtptr[i] != 2) goto bad_prefix;
        int outputs = 0;
        for (uint32_t i = 0; i < inst_count - 2; i++) {
            switch (ops[i].op) {
                case 1: case 2: case 3: /* constant, load, store */
                case 30: case 31: case 32: case 33: /* f64 arithmetic */
                    break;
                case 59:
                    if (ops[i].dst != outputs++) goto bad_prefix;
                    break;
                default: goto bad_prefix;
            }
        }
        if (outputs != rtlen) goto bad_prefix;
    }
    ZaVmCapsule *obj = (ZaVmCapsule *)calloc(1, sizeof(ZaVmCapsule));
    if (!obj) return PyErr_NoMemory();
    obj->owned_code = (ZaVmInst *)malloc((size_t)clen);
    obj->owned_consts = klen > 0 ? (uint64_t *)malloc((size_t)klen) : NULL;
    if (!obj->owned_code || (klen > 0 && !obj->owned_consts)) {
        free(obj->owned_code);
        free(obj->owned_consts);
        free(obj);
        return PyErr_NoMemory();
    }
    memcpy(obj->owned_code, cptr, (size_t)clen);
    if (klen > 0) memcpy(obj->owned_consts, kptr, (size_t)klen);

    obj->prog.code = obj->owned_code;
    obj->prog.code_len = inst_count;
    obj->prog.consts = obj->owned_consts;
    obj->prog.consts_len = const_count;
    if (pklen > 0) {
        memcpy(obj->prog.param_kinds, pkptr, (size_t)pklen);
        memcpy(obj->prog.param_slots, psptr, (size_t)pslen);
    }
    obj->prog.nparams = (uint8_t)pklen;
    obj->prog.nslots = (uint8_t)nslots;
    obj->prog.nregs = (uint8_t)nregs;
    obj->prog.nfresh = (uint8_t)fklen;
    if (fklen > 0) memcpy(obj->prog.fresh_kinds, fkptr, (size_t)fklen);
    obj->prog.ret_kind = (uint8_t)ret_kind;
    obj->prog.ret_tuple_len = (uint8_t)rtlen;
    if (!resume_byte && rtlen > 0) memcpy(obj->prog.ret_tuple_kinds, rtptr, (size_t)rtlen);
    obj->prog.stream_inputs = stream_inputs ? 1 : 0;
    obj->prog.is_recursive = is_recursive ? 1 : 0;
    obj->prog.can_release_gil = can_release_gil ? 1 : 0;
    obj->prog.shared_slots = shared_slots ? 1 : 0;
    obj->prog.entry_pc = entry_pc;

    if (resume_byte) {
        obj->prefix.run = za_vm_prefix;
        obj->prefix.program = &obj->prog;
        obj->prefix.resume_byte = resume_byte;
        obj->prefix.inputs = (unsigned int)pklen;
        obj->prefix.outputs = (unsigned int)rtlen;
    } else {
        obj->header.fn = za_vm_exec;
        obj->header.ctx = &obj->prog;
    }

    PyObject *cap = PyCapsule_New(obj, resume_byte ? EPONA_PREFIX_CAP : "epona.ctx_native_fn",
                                  release_vm_kernel_capsule);
    if (!cap) {
        free(obj->owned_code);
        free(obj->owned_consts);
        free(obj);
        return NULL;
    }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
bad_prefix:
    PyErr_SetString(PyExc_ValueError, "invalid scalar prefix program");
    return NULL;
}

static PyObject *py_try_poly_range_sum(PyObject *m, PyObject *args) {
    PyObject *a0, *a1, *a2, *a3, *a4, *a5, *a6, *a7;
    if (!PyArg_ParseTuple(args, "OOOOOOOO", &a0, &a1, &a2, &a3, &a4, &a5, &a6, &a7)) return NULL;
    return za_try_poly_range_sum(m, a0, a1, a2, a3, a4, a5, a6, a7);
}

static PyObject *py_try_linear_recurrence2(PyObject *m, PyObject *args) {
    PyObject *a0, *a1, *a2, *a3, *a4, *a5, *a6, *mod_o = Py_None;
    int return_b = 0;
    if (!PyArg_ParseTuple(args, "OOOOOOO|Op", &a0, &a1, &a2, &a3, &a4, &a5, &a6, &mod_o, &return_b)) return NULL;
    return za_try_linear_recurrence2(m, a0, a1, a2, a3, a4, a5, a6, mod_o, return_b);
}

static PyObject *py_make_mod_ring(PyObject *m, PyObject *mod_obj) {
    ZaModRingCtx ctx;
    if (!za_modring_init(m, mod_obj, &ctx)) {
        PyErr_SetString(PyExc_ValueError, "WideModRing requires an odd integer modulus in [3, 2^256 - 1]");
        return NULL;
    }
    ModuleState *st = PyModule_GetState(m);
    WideModRingObject *obj = (WideModRingObject *)st->modring_alloc(st->modring_type, 0);
    if (!obj) return NULL;
    Py_INCREF(m);
    obj->module_ref = m;
    obj->ctx = ctx;
    return (PyObject *)obj;
}

static PyObject *py_wide_modpow(PyObject *m, PyObject *args) {
    PyObject *b = NULL, *e = NULL, *mod = NULL;
    if (!PyArg_ParseTuple(args, "OOO", &b, &e, &mod)) return NULL;
    return za_try_wide_modpow(m, b, e, mod);
}

static PyObject *py_wide_modinv(PyObject *m, PyObject *args) {
    PyObject *a = NULL, *mod = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &mod)) return NULL;
    return za_try_wide_modinv(m, a, mod);
}

static PyObject *py_wide_gcd(PyObject *m, PyObject *args) {
    PyObject *a = NULL, *b = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &b)) return NULL;
    return za_try_wide_gcd(m, a, b);
}

static PyObject *py_wide_isqrt(PyObject *m, PyObject *n) {
    return za_try_wide_isqrt(m, n);
}

static void release_direct_kernel_capsule(PyObject *cap) {
    PyObject *ctx = (PyObject *)PyCapsule_GetContext(cap);
    Py_XDECREF(ctx);
}

static PyObject *py_try_rlp_decode(PyObject *m, PyObject *args) {
    PyObject *data = NULL; int strict = 1;
    if (!PyArg_ParseTuple(args, "O|p", &data, &strict)) return NULL;
    return za_try_rlp_decode(m, data, strict);
}

static PyObject *py_try_abi_encode(PyObject *m, PyObject *args) {
    PyObject *types = NULL, *vals = NULL;
    if (!PyArg_ParseTuple(args, "OO", &types, &vals)) return NULL;
    return za_try_abi_encode(m, types, vals);
}

static PyObject *py_try_abi_decode(PyObject *m, PyObject *args) {
    PyObject *types = NULL, *data = NULL;
    int strict = 1, checksum_addr = 0;
    PyObject *currency_cls = Py_None, *hexbytes_cls = Py_None, *names = Py_None;
    if (!PyArg_ParseTuple(args, "OO|ppOOO", &types, &data, &strict, &checksum_addr,
                          &currency_cls, &hexbytes_cls, &names)) {
        return NULL;
    }
    return za_try_abi_decode(
        m, types, data, strict, checksum_addr,
        currency_cls == Py_None ? NULL : currency_cls,
        hexbytes_cls == Py_None ? NULL : hexbytes_cls,
        names == Py_None ? NULL : names
    );
}

static PyObject *abi_to_checksum_address(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_to_checksum_address(g_core_module_ref, args[0]), guard_failed);
}

static PyObject *abi_is_checksum_address(PyObject *const *args, Py_ssize_t nargs, PyObject *globals, int *guard_failed) {
    (void)globals;
    if (nargs != 1 || !g_core_module_ref) { *guard_failed = 1; return NULL; }
    return abi_finish(za_try_is_checksum_address(g_core_module_ref, args[0]), guard_failed);
}

static PyObject *py_get_direct_kernel(PyObject *m, PyObject *arg) {
    if (!PyUnicode_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "kernel name must be str");
        return NULL;
    }
    Py_ssize_t nlen = 0;
    const char *name = PyUnicode_AsUTF8AndSize(arg, &nlen);
    if (!name) return NULL;
    (void)nlen;
    void *fn = NULL;
    const char *cap_name = "epona.native_fn";
    if (strcmp(name, "sum_i64_seq_0") == 0) fn = (void *)abi_sum_i64_seq_0;
    else if (strcmp(name, "range_sum_0") == 0) fn = (void *)abi_range_sum_0;
    else if (strcmp(name, "sum_f64_loop_0") == 0) fn = (void *)abi_sum_f64_loop_0;
    else if (strcmp(name, "dot_i64_loop_0") == 0) fn = (void *)abi_dot_i64_loop_0;
    else if (strcmp(name, "dot_f64_loop_0") == 0) fn = (void *)abi_dot_f64_loop_0;
    else if (strcmp(name, "min_i64_seq") == 0) fn = (void *)abi_min_i64_seq;
    else if (strcmp(name, "max_i64_seq") == 0) fn = (void *)abi_max_i64_seq;
    else if (strcmp(name, "min_f64_seq") == 0) fn = (void *)abi_min_f64_seq;
    else if (strcmp(name, "max_f64_seq") == 0) fn = (void *)abi_max_f64_seq;
    else if (strcmp(name, "count_byte_0") == 0) fn = (void *)abi_count_byte_0;
    else if (strcmp(name, "byte_freq") == 0) fn = (void *)abi_byte_freq;
    else if (strcmp(name, "to_checksum_address") == 0) fn = (void *)abi_to_checksum_address;
    else if (strcmp(name, "is_checksum_address") == 0) fn = (void *)abi_is_checksum_address;
    else if (strcmp(name, "affine_plan_fn") == 0) {
        fn = (void *)abi_eval_affine_plan;
        cap_name = "epona.ctx_fn_ptr";
    }
    else Py_RETURN_NONE;

    PyObject *cap = PyCapsule_New(fn, cap_name, release_direct_kernel_capsule);
    if (!cap) return NULL;
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
}

/* =========================================================================
 * SIMD HTML Escape (MarkupSafe / Jinja2 / Django) + NetworkX CSR Kernels
 * ========================================================================= */

extern Py_ssize_t za_html_escape_measure(const uint8_t *src, size_t len, uint8_t mode);
extern size_t za_html_escape_write(const uint8_t *src, size_t len, uint8_t mode, uint8_t *dst);

extern int za_graph_betweenness_unweighted(
    uint32_t n,
    const uint32_t *offsets,
    const uint32_t *neighbors,
    const uint32_t *sources,
    uint32_t nsources,
    uint8_t is_sampled,
    uint8_t directed,
    uint8_t normalized,
    uint8_t endpoints,
    double *out_bc
);

extern int za_graph_triangles(
    uint32_t n,
    const uint32_t *offsets,
    const uint32_t *neighbors,
    uint64_t *out_tri
);

extern int za_graph_dag_descendant_counts(uint32_t, const uint32_t *, const uint32_t *, uint32_t *);

extern int za_graph_dijkstra_length(
    uint32_t n,
    const uint32_t *offsets,
    const uint32_t *neighbors,
    const double *weights,
    uint32_t source,
    uint8_t has_cutoff,
    double cutoff,
    uint8_t check_exact_int,
    double *out_dist,
    uint8_t *out_reached
);

typedef struct {
    PyTypeObject *target_cls; /* Owned ref, or NULL for plain str */
    newfunc str_tp_new;
    uint8_t mode;             /* 0=markupsafe, 1=django/stdlib */
    uint8_t passthrough_self; /* 1=return exact target_cls instances untouched */
} ZaHtmlEscapeCtx;

static inline PyObject *html_escape_fast_core(
    const ZaHtmlEscapeCtx *ctx,
    PyObject *arg,
    int *is_hit
) {
    if (PyUnicode_CheckExact(arg)) {
        Py_ssize_t slen = 0;
        const char *utf8 = PyUnicode_AsUTF8AndSize(arg, &slen);
        if (!utf8) {
            // HTML escaping accepts lone surrogates in ordinary Unicode strings.
            if (PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) {
                PyErr_Clear();
                *is_hit = 0;
                return NULL;
            }
            *is_hit = 1;
            return NULL;
        }
        Py_ssize_t out_len = za_html_escape_measure((const uint8_t *)utf8, (size_t)slen, ctx->mode);
        PyObject *escaped = NULL;
        if (out_len < 0) {
            Py_INCREF(arg);
            escaped = arg;
        } else {
            char stk[2048];
            char *buf = stk;
            if ((size_t)out_len > sizeof(stk)) {
                buf = (char *)malloc((size_t)out_len);
                if (!buf) {
                    *is_hit = 1;
                    return PyErr_NoMemory();
                }
            }
            za_html_escape_write((const uint8_t *)utf8, (size_t)slen, ctx->mode, (uint8_t *)buf);
            escaped = PyUnicode_FromStringAndSize(buf, out_len);
            if (buf != stk) free(buf);
            if (!escaped) {
                *is_hit = 1;
                return NULL;
            }
        }
        *is_hit = 1;
        if (ctx->target_cls == NULL) {
            return escaped;
        }
        PyObject *tup = PyTuple_New(1);
        if (!tup) {
            Py_DECREF(escaped);
            return NULL;
        }
        PyTuple_SetItem(tup, 0, escaped); /* steals escaped */
        PyObject *res = ctx->str_tp_new(ctx->target_cls, tup, NULL);
        Py_DECREF(tup);
        return res;
    }
    if (ctx->passthrough_self && ctx->target_cls != NULL && Py_IS_TYPE(arg, ctx->target_cls)) {
        *is_hit = 1;
        Py_INCREF(arg);
        return arg;
    }
    *is_hit = 0;
    return NULL;
}

typedef struct {
    ZaCtxKernel header;
    ZaHtmlEscapeCtx ctx;
} ZaHtmlEscapeCapsule;

static void release_html_escape_capsule(PyObject *cap) {
    ZaHtmlEscapeCapsule *obj = (ZaHtmlEscapeCapsule *)PyCapsule_GetPointer(cap, "epona.ctx_native_fn");
    if (obj) {
        Py_XDECREF((PyObject *)obj->ctx.target_cls);
        free(obj);
    }
    PyObject *ctx = (PyObject *)PyCapsule_GetContext(cap);
    Py_XDECREF(ctx);
}

static PyObject *abi_html_escape(
    const void *ctx,
    PyObject *const *args,
    Py_ssize_t nargs,
    PyObject *globals,
    int *guard_failed
) {
    (void)globals;
    if (nargs != 1 || ctx == NULL) {
        *guard_failed = 1;
        return NULL;
    }
    int is_hit = 0;
    PyObject *res = html_escape_fast_core((const ZaHtmlEscapeCtx *)ctx, args[0], &is_hit);
    if (!is_hit) {
        *guard_failed = 1;
        return NULL;
    }
    *guard_failed = 0;
    return res;
}

static PyObject *py_make_html_escape_capsule(PyObject *m, PyObject *args) {
    PyObject *cls_obj = Py_None;
    unsigned int mode = 0;
    int passthrough_self = 1;
    if (!PyArg_ParseTuple(args, "OIp", &cls_obj, &mode, &passthrough_self)) return NULL;
    if (cls_obj != Py_None && !PyType_Check(cls_obj)) {
        PyErr_SetString(PyExc_TypeError, "target_cls must be a type or None");
        return NULL;
    }
    if (mode > 1) {
        PyErr_SetString(PyExc_ValueError, "mode must be 0 (markupsafe) or 1 (django)");
        return NULL;
    }
    newfunc str_new = (newfunc)PyType_GetSlot(&PyUnicode_Type, Py_tp_new);
    if (!str_new) return NULL;

    ZaHtmlEscapeCapsule *obj = (ZaHtmlEscapeCapsule *)calloc(1, sizeof(ZaHtmlEscapeCapsule));
    if (!obj) return PyErr_NoMemory();
    if (cls_obj != Py_None) {
        Py_INCREF(cls_obj);
        obj->ctx.target_cls = (PyTypeObject *)cls_obj;
    }
    obj->ctx.str_tp_new = str_new;
    obj->ctx.mode = (uint8_t)mode;
    obj->ctx.passthrough_self = passthrough_self ? 1 : 0;
    obj->header.fn = abi_html_escape;
    obj->header.ctx = &obj->ctx;

    PyObject *cap = PyCapsule_New(obj, "epona.ctx_native_fn", release_html_escape_capsule);
    if (!cap) {
        Py_XDECREF((PyObject *)obj->ctx.target_cls);
        free(obj);
        return NULL;
    }
    Py_INCREF(m);
    if (PyCapsule_SetContext(cap, m) < 0) {
        Py_DECREF(m);
        Py_DECREF(cap);
        return NULL;
    }
    return cap;
}

typedef struct {
    PyObject_HEAD
    ZaHtmlEscapeCtx ctx;
    PyObject *fallback;
    uint64_t hits;
    uint64_t fallbacks;
} HtmlEscaperObject;

static void HtmlEscaper_dealloc(HtmlEscaperObject *self) {
    Py_CLEAR(self->ctx.target_cls);
    Py_CLEAR(self->fallback);
    PyTypeObject *tp = Py_TYPE((PyObject *)self);
    ((freefunc)PyType_GetSlot(tp, Py_tp_free))((PyObject *)self);
    Py_DECREF((PyObject *)tp);
}

static PyObject *HtmlEscaper_call(HtmlEscaperObject *self, PyObject *args, PyObject *kwargs) {
    if (kwargs == NULL && PyTuple_Size(args) == 1) {
        PyObject *arg = PyTuple_GetItem(args, 0);
        int is_hit = 0;
        PyObject *res = html_escape_fast_core(&self->ctx, arg, &is_hit);
        if (is_hit) {
            if (res != NULL) self->hits++;
            return res;
        }
    }
    self->fallbacks++;
    if (self->fallback != NULL) {
        return PyObject_Call(self->fallback, args, kwargs);
    }
    PyErr_SetString(PyExc_TypeError, "HtmlEscaper fallback not configured");
    return NULL;
}

static PyObject *HtmlEscaper_stats(HtmlEscaperObject *self, PyObject *Py_UNUSED(ignored)) {
    return Py_BuildValue("(KK)", (unsigned long long)self->hits, (unsigned long long)self->fallbacks);
}

static PyMethodDef HtmlEscaper_methods[] = {
    {"stats", (PyCFunction)HtmlEscaper_stats, METH_NOARGS, "Return (hits, fallbacks)."},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot HtmlEscaper_slots[] = {
    {Py_tp_dealloc, HtmlEscaper_dealloc},
    {Py_tp_call, HtmlEscaper_call},
    {Py_tp_methods, HtmlEscaper_methods},
    {0, NULL}
};

static PyType_Spec HtmlEscaper_spec = {
    .name = "_epona_core.HtmlEscaper",
    .basicsize = sizeof(HtmlEscaperObject),
    .flags = Py_TPFLAGS_DEFAULT,
    .slots = HtmlEscaper_slots,
};

static PyObject *py_make_html_escaper(PyObject *m, PyObject *args) {
    PyObject *cls_obj = Py_None;
    unsigned int mode = 0;
    int passthrough_self = 1;
    PyObject *fallback = NULL;
    if (!PyArg_ParseTuple(args, "OIpO", &cls_obj, &mode, &passthrough_self, &fallback)) return NULL;
    if (cls_obj != Py_None && !PyType_Check(cls_obj)) {
        PyErr_SetString(PyExc_TypeError, "target_cls must be a type or None");
        return NULL;
    }
    if (mode > 1) {
        PyErr_SetString(PyExc_ValueError, "mode must be 0 (markupsafe) or 1 (django)");
        return NULL;
    }
    newfunc str_new = (newfunc)PyType_GetSlot(&PyUnicode_Type, Py_tp_new);
    if (!str_new) return NULL;
    ModuleState *st = PyModule_GetState(m);
    HtmlEscaperObject *obj = (HtmlEscaperObject *)st->html_escaper_alloc(st->html_escaper_type, 0);
    if (!obj) return NULL;
    if (cls_obj != Py_None) {
        Py_INCREF(cls_obj);
        obj->ctx.target_cls = (PyTypeObject *)cls_obj;
    } else {
        obj->ctx.target_cls = NULL;
    }
    obj->ctx.str_tp_new = str_new;
    obj->ctx.mode = (uint8_t)mode;
    obj->ctx.passthrough_self = passthrough_self ? 1 : 0;
    Py_INCREF(fallback);
    obj->fallback = fallback;
    obj->hits = 0;
    obj->fallbacks = 0;
    return (PyObject *)obj;
}

/* ---- NetworkX CSR Builder & Graph Kernels ---- */

typedef struct {
    uint32_t n;
    uint32_t m;
    PyObject *node_to_idx;   /* owned dict: node -> PyLong(idx) */
    PyObject **idx_to_node;  /* borrowed refs from adj keys */
    uint32_t *offsets;       /* len n + 1 */
    uint32_t *neighbors;     /* len m */
    double *weights;         /* NULL unless need_weights */
    int all_int_weights;
} CsrGraph;

static void csr_free(CsrGraph *g) {
    Py_XDECREF(g->node_to_idx);
    free(g->idx_to_node);
    free(g->offsets);
    free(g->neighbors);
    free(g->weights);
    memset(g, 0, sizeof(*g));
}

/* Returns: 1 = ok, 0 = guard fallback (no exception), -1 = Python error */
static int exact_graph_key(PyObject *key) {
    return PyLong_CheckExact(key) || PyBool_Check(key) || PyUnicode_CheckExact(key) || PyBytes_CheckExact(key);
}

static int build_csr_from_adj(
    PyObject *adj,
    int need_weights,
    PyObject *weight_key,
    int exact_keys,
    CsrGraph *out
) {
    memset(out, 0, sizeof(*out));
    if (!PyDict_CheckExact(adj)) return 0;
    /* Allocate the GC-tracked owner before taking measurements or borrowing
     * references from the mutable adjacency dictionaries. */
    out->node_to_idx = PyDict_New();
    if (!out->node_to_idx) return -1;
    Py_ssize_t n_ss = PyDict_Size(adj);
    if (n_ss < 0 || (uint64_t)n_ss > 0x7FFFFFFFu || (exact_keys && n_ss > 4096)) {
        csr_free(out);
        return n_ss < 0 ? -1 : 0;
    }
    uint32_t n = (uint32_t)n_ss;
    out->n = n;
    out->all_int_weights = 1;

    out->idx_to_node = (PyObject **)malloc((size_t)(n > 0 ? n : 1) * sizeof(PyObject *));
    out->offsets = (uint32_t *)malloc((size_t)(n + 1) * sizeof(uint32_t));
    if (!out->node_to_idx || !out->idx_to_node || !out->offsets) {
        csr_free(out);
        PyErr_NoMemory();
        return -1;
    }

    Py_ssize_t pos = 0;
    PyObject *key = NULL, *val = NULL;
    uint32_t idx = 0;
    uint64_t total_edges = 0;
    while (PyDict_Next(adj, &pos, &key, &val)) {
        if (!PyDict_CheckExact(val) || (exact_keys && !exact_graph_key(key))) {
            csr_free(out);
            return 0;
        }
        out->idx_to_node[idx] = key;
        PyObject *py_idx = PyLong_FromUnsignedLong((unsigned long)idx);
        if (!py_idx) {
            csr_free(out);
            return -1;
        }
        if (PyDict_SetItem(out->node_to_idx, key, py_idx) < 0) {
            Py_DECREF(py_idx);
            csr_free(out);
            return -1;
        }
        Py_DECREF(py_idx);
        Py_ssize_t deg = PyDict_Size(val);
        if (deg < 0) {
            csr_free(out);
            return -1;
        }
        total_edges += (uint64_t)deg;
        idx++;
    }
    if (total_edges > 0x7FFFFFFFu || (exact_keys && total_edges > 1024 * 1024)) {
        csr_free(out);
        return 0;
    }

    out->neighbors = (uint32_t *)malloc((size_t)(total_edges > 0 ? total_edges : 1) * sizeof(uint32_t));
    if (!out->neighbors) {
        csr_free(out);
        PyErr_NoMemory();
        return -1;
    }
    if (need_weights) {
        out->weights = (double *)malloc((size_t)(total_edges > 0 ? total_edges : 1) * sizeof(double));
        if (!out->weights) {
            csr_free(out);
            PyErr_NoMemory();
            return -1;
        }
    }

    uint32_t epos = 0;
    pos = 0;
    idx = 0;
    while (PyDict_Next(adj, &pos, &key, &val)) {
        out->offsets[idx] = epos;
        Py_ssize_t npos = 0;
        PyObject *nbr = NULL, *ed = NULL;
        while (PyDict_Next(val, &npos, &nbr, &ed)) {
            if (exact_keys && !exact_graph_key(nbr)) {
                csr_free(out);
                return 0;
            }
            PyObject *nbr_idx_obj = PyDict_GetItemWithError(out->node_to_idx, nbr);
            if (!nbr_idx_obj) {
                if (PyErr_Occurred()) {
                    csr_free(out);
                    return -1;
                }
                csr_free(out);
                return 0;
            }
            unsigned long nidx = PyLong_AsUnsignedLong(nbr_idx_obj);
            if (nidx == (unsigned long)-1 && PyErr_Occurred()) {
                csr_free(out);
                return -1;
            }
            if (need_weights) {
                if (!PyDict_CheckExact(ed)) {
                    csr_free(out);
                    return 0;
                }
                PyObject *wobj = PyDict_GetItemWithError(ed, weight_key);
                double wv = 1.0;
                if (wobj == NULL) {
                    if (PyErr_Occurred()) {
                        csr_free(out);
                        return -1;
                    }
                    wv = 1.0;
                } else if (wobj == Py_None) {
                    /* Hidden edge in NetworkX */
                    continue;
                } else if (PyLong_CheckExact(wobj)) {
                    int ov = 0;
                    long long iv = PyLong_AsLongLongAndOverflow(wobj, &ov);
                    if (ov != 0 || (iv == -1 && PyErr_Occurred()) || iv < 0 || iv > (1LL << 50)) {
                        if (PyErr_Occurred()) PyErr_Clear();
                        csr_free(out);
                        return 0;
                    }
                    wv = (double)iv;
                } else if (PyFloat_CheckExact(wobj)) {
                    wv = PyFloat_AsDouble(wobj);
                    if (wv != wv || wv < 0.0) { /* NaN or negative -> let NetworkX handle/raise */
                        csr_free(out);
                        return 0;
                    }
                    out->all_int_weights = 0;
                } else {
                    csr_free(out);
                    return 0;
                }
                out->weights[epos] = wv;
            }
            out->neighbors[epos] = (uint32_t)nidx;
            epos++;
        }
        idx++;
    }
    out->offsets[n] = epos;
    out->m = epos;
    return 1;
}

static PyObject *py_dag_descendant_counts(PyObject *m, PyObject *adj) {
    CsrGraph graph;
    int status = build_csr_from_adj(adj, 0, NULL, 1, &graph);
    if (status <= 0) return status == 0 ? za_return_fallback(m) : NULL;
    uint32_t *counts = PyMem_Malloc(((size_t)graph.n + 1) * sizeof(*counts));
    PyObject *result = NULL;
    if (!counts) {
        PyErr_NoMemory();
    } else if (za_graph_dag_descendant_counts(graph.n, graph.offsets, graph.neighbors, counts) != 0) {
        result = za_return_fallback(m);
    } else {
        result = PyDict_New();
        for (uint32_t i = 0; result && i < graph.n; i++) {
            PyObject *count = PyLong_FromUnsignedLong(counts[i]);
            if (!count || PyDict_SetItem(result, graph.idx_to_node[i], count) < 0) Py_CLEAR(result);
            Py_XDECREF(count);
        }
    }
    PyMem_Free(counts);
    csr_free(&graph);
    return result;
}

static PyObject *py_try_nx_betweenness_unweighted(PyObject *m, PyObject *args) {
    PyObject *adj = NULL;
    PyObject *sources_obj = Py_None;
    int directed = 0, normalized = 1, endpoints = 0;
    if (!PyArg_ParseTuple(args, "OOppp", &adj, &sources_obj, &directed, &normalized, &endpoints)) {
        return NULL;
    }
    ModuleState *st = PyModule_GetState(m);
    CsrGraph g;
    int rc = build_csr_from_adj(adj, 0, NULL, 0, &g);
    if (rc < 0) return NULL;
    if (rc == 0) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    uint32_t *sources = NULL;
    uint32_t nsources = 0;
    uint8_t is_sampled = 0;
    if (sources_obj == Py_None) {
        nsources = g.n;
        sources = (uint32_t *)malloc((size_t)(nsources > 0 ? nsources : 1) * sizeof(uint32_t));
        if (!sources) {
            csr_free(&g);
            return PyErr_NoMemory();
        }
        for (uint32_t i = 0; i < nsources; i++) sources[i] = i;
    } else if (PyList_CheckExact(sources_obj) || PyTuple_CheckExact(sources_obj)) {
        is_sampled = 1;
        Py_ssize_t slen = PyList_CheckExact(sources_obj) ? PyList_Size(sources_obj) : PyTuple_Size(sources_obj);
        if (slen < 0 || (uint64_t)slen > 0x7FFFFFFFu) {
            csr_free(&g);
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
        nsources = (uint32_t)slen;
        sources = (uint32_t *)malloc((size_t)(nsources > 0 ? nsources : 1) * sizeof(uint32_t));
        if (!sources) {
            csr_free(&g);
            return PyErr_NoMemory();
        }
        int is_list = PyList_CheckExact(sources_obj);
        for (uint32_t i = 0; i < nsources; i++) {
            PyObject *sobj = is_list ? PyList_GetItem(sources_obj, (Py_ssize_t)i) : PyTuple_GetItem(sources_obj, (Py_ssize_t)i);
            PyObject *sidx_obj = PyDict_GetItemWithError(g.node_to_idx, sobj);
            if (!sidx_obj) {
                free(sources);
                csr_free(&g);
                if (PyErr_Occurred()) return NULL;
                Py_INCREF(st->guard_fallback);
                return st->guard_fallback;
            }
            sources[i] = (uint32_t)PyLong_AsUnsignedLong(sidx_obj);
        }
    } else {
        csr_free(&g);
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    double *out_bc = (double *)malloc((size_t)(g.n > 0 ? g.n : 1) * sizeof(double));
    if (!out_bc) {
        free(sources);
        csr_free(&g);
        return PyErr_NoMemory();
    }

    int zrc = za_graph_betweenness_unweighted(
        g.n, g.offsets, g.neighbors, sources, nsources,
        is_sampled, (uint8_t)(directed ? 1 : 0),
        (uint8_t)(normalized ? 1 : 0), (uint8_t)(endpoints ? 1 : 0),
        out_bc
    );
    free(sources);
    if (zrc != 0) {
        free(out_bc);
        csr_free(&g);
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    PyObject *res = PyDict_New();
    if (!res) {
        free(out_bc);
        csr_free(&g);
        return NULL;
    }
    for (uint32_t i = 0; i < g.n; i++) {
        PyObject *fv = PyFloat_FromDouble(out_bc[i]);
        if (!fv || PyDict_SetItem(res, g.idx_to_node[i], fv) < 0) {
            Py_XDECREF(fv);
            Py_DECREF(res);
            free(out_bc);
            csr_free(&g);
            return NULL;
        }
        Py_DECREF(fv);
    }
    free(out_bc);
    csr_free(&g);
    return res;
}

static PyObject *py_try_nx_triangles(PyObject *m, PyObject *args) {
    PyObject *adj = NULL;
    PyObject *nodes_obj = Py_None;
    if (!PyArg_ParseTuple(args, "O|O", &adj, &nodes_obj)) return NULL;
    ModuleState *st = PyModule_GetState(m);

    CsrGraph g;
    int rc = build_csr_from_adj(adj, 0, NULL, 0, &g);
    if (rc < 0) return NULL;
    if (rc == 0) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    uint64_t *out_tri = (uint64_t *)malloc((size_t)(g.n > 0 ? g.n : 1) * sizeof(uint64_t));
    if (!out_tri) {
        csr_free(&g);
        return PyErr_NoMemory();
    }
    int zrc = za_graph_triangles(g.n, g.offsets, g.neighbors, out_tri);
    if (zrc != 0) {
        free(out_tri);
        csr_free(&g);
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    PyObject *res = NULL;
    if (nodes_obj == Py_None) {
        res = PyDict_New();
        if (res) {
            for (uint32_t i = 0; i < g.n; i++) {
                PyObject *iv = PyLong_FromUnsignedLongLong((unsigned long long)out_tri[i]);
                if (!iv || PyDict_SetItem(res, g.idx_to_node[i], iv) < 0) {
                    Py_XDECREF(iv);
                    Py_CLEAR(res);
                    break;
                }
                Py_DECREF(iv);
            }
        }
    } else {
        /* Check if nodes_obj is a single node in G */
        PyObject *single_idx = PyDict_GetItemWithError(g.node_to_idx, nodes_obj);
        if (single_idx != NULL) {
            uint32_t idx = (uint32_t)PyLong_AsUnsignedLong(single_idx);
            res = PyLong_FromUnsignedLongLong((unsigned long long)out_tri[idx]);
        } else {
            if (PyErr_Occurred()) PyErr_Clear();
            /* Iterable of nodes */
            PyObject *it = PyObject_GetIter(nodes_obj);
            if (!it) {
                PyErr_Clear();
                free(out_tri);
                csr_free(&g);
                Py_INCREF(st->guard_fallback);
                return st->guard_fallback;
            }
            res = PyDict_New();
            if (res) {
                PyObject *item = NULL;
                while ((item = PyIter_Next(it)) != NULL) {
                    PyObject *idx_o = PyDict_GetItemWithError(g.node_to_idx, item);
                    if (!idx_o) {
                        Py_DECREF(item);
                        Py_DECREF(it);
                        Py_DECREF(res);
                        if (PyErr_Occurred()) PyErr_Clear();
                        free(out_tri);
                        csr_free(&g);
                        Py_INCREF(st->guard_fallback);
                        return st->guard_fallback;
                    }
                    uint32_t idx = (uint32_t)PyLong_AsUnsignedLong(idx_o);
                    PyObject *iv = PyLong_FromUnsignedLongLong((unsigned long long)out_tri[idx]);
                    if (!iv || PyDict_SetItem(res, item, iv) < 0) {
                        Py_XDECREF(iv);
                        Py_DECREF(item);
                        Py_CLEAR(res);
                        break;
                    }
                    Py_DECREF(iv);
                    Py_DECREF(item);
                }
                if (PyErr_Occurred()) {
                    Py_CLEAR(res);
                }
            }
            Py_DECREF(it);
        }
    }
    free(out_tri);
    csr_free(&g);
    return res;
}

static PyObject *py_try_nx_dijkstra_length(PyObject *m, PyObject *args) {
    PyObject *adj = NULL;
    PyObject *source_obj = NULL;
    PyObject *cutoff_obj = Py_None;
    PyObject *weight_key = NULL;
    if (!PyArg_ParseTuple(args, "OOOO", &adj, &source_obj, &cutoff_obj, &weight_key)) return NULL;
    ModuleState *st = PyModule_GetState(m);

    if (!PyUnicode_CheckExact(weight_key)) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }
    uint8_t has_cutoff = 0;
    double cutoff = 0.0;
    if (cutoff_obj != Py_None) {
        if (PyLong_CheckExact(cutoff_obj)) {
            int ov = 0;
            long long cv = PyLong_AsLongLongAndOverflow(cutoff_obj, &ov);
            if (ov != 0 || (cv == -1 && PyErr_Occurred()) || cv < 0 || cv > (1LL << 50)) {
                if (PyErr_Occurred()) PyErr_Clear();
                Py_INCREF(st->guard_fallback);
                return st->guard_fallback;
            }
            cutoff = (double)cv;
            has_cutoff = 1;
        } else if (PyFloat_CheckExact(cutoff_obj)) {
            cutoff = PyFloat_AsDouble(cutoff_obj);
            if (cutoff != cutoff || cutoff < 0.0) {
                Py_INCREF(st->guard_fallback);
                return st->guard_fallback;
            }
            has_cutoff = 1;
        } else {
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
    }

    CsrGraph g;
    int rc = build_csr_from_adj(adj, 1, weight_key, 0, &g);
    if (rc < 0) return NULL;
    if (rc == 0) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    PyObject *src_idx_obj = PyDict_GetItemWithError(g.node_to_idx, source_obj);
    if (!src_idx_obj) {
        csr_free(&g);
        if (PyErr_Occurred()) return NULL;
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }
    uint32_t src_idx = (uint32_t)PyLong_AsUnsignedLong(src_idx_obj);

    double *out_dist = (double *)malloc((size_t)(g.n > 0 ? g.n : 1) * sizeof(double));
    uint8_t *out_reached = (uint8_t *)malloc((size_t)(g.n > 0 ? g.n : 1) * sizeof(uint8_t));
    if (!out_dist || !out_reached) {
        free(out_dist);
        free(out_reached);
        csr_free(&g);
        return PyErr_NoMemory();
    }

    int zrc = za_graph_dijkstra_length(
        g.n, g.offsets, g.neighbors, g.weights, src_idx,
        has_cutoff, cutoff, (uint8_t)(g.all_int_weights ? 1 : 0),
        out_dist, out_reached
    );
    if (zrc != 0) {
        free(out_dist);
        free(out_reached);
        csr_free(&g);
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    PyObject *res = PyDict_New();
    if (!res) {
        free(out_dist);
        free(out_reached);
        csr_free(&g);
        return NULL;
    }
    for (uint32_t i = 0; i < g.n; i++) {
        if (!out_reached[i]) continue;
        PyObject *dv = (i == src_idx || g.all_int_weights)
            ? PyLong_FromLongLong((long long)out_dist[i])
            : PyFloat_FromDouble(out_dist[i]);
        if (!dv || PyDict_SetItem(res, g.idx_to_node[i], dv) < 0) {
            Py_XDECREF(dv);
            Py_DECREF(res);
            free(out_dist);
            free(out_reached);
            csr_free(&g);
            return NULL;
        }
        Py_DECREF(dv);
    }
    free(out_dist);
    free(out_reached);
    csr_free(&g);
    return res;
}

typedef struct {
    PyObject_HEAD
    PyObject *adj;       /* Strong ref to G._adj dict */
    PyObject *ebunch;    /* Strong ref to exact list or tuple of 2-tuples */
    Py_ssize_t index;
    uint8_t kind;        /* 0 = jaccard_coefficient, 1 = preferential_attachment */
    uint8_t is_list;
} NxLinkPredIterObject;

static int NxLinkPredIter_traverse(NxLinkPredIterObject *self, visitproc visit, void *arg) {
    Py_VISIT(self->adj);
    Py_VISIT(self->ebunch);
    return 0;
}

static int NxLinkPredIter_clear(NxLinkPredIterObject *self) {
    Py_CLEAR(self->adj);
    Py_CLEAR(self->ebunch);
    return 0;
}

static void NxLinkPredIter_dealloc(NxLinkPredIterObject *self) {
    PyObject_GC_UnTrack(self);
    Py_CLEAR(self->adj);
    Py_CLEAR(self->ebunch);
    PyTypeObject *tp = Py_TYPE((PyObject *)self);
    ((freefunc)PyType_GetSlot(tp, Py_tp_free))((PyObject *)self);
    Py_DECREF((PyObject *)tp);
}

static PyObject *NxLinkPredIter_next(NxLinkPredIterObject *self) {
    PyObject *ebunch = self->ebunch;
    PyObject *adj = self->adj;
    if (!ebunch || !adj) return NULL;

    Py_ssize_t len = self->is_list ? PyList_Size(ebunch) : PyTuple_Size(ebunch);
    if (self->index >= len) {
        return NULL;
    }
    PyObject *pair = self->is_list ? PyList_GetItem(ebunch, self->index)
                                   : PyTuple_GetItem(ebunch, self->index);
    self->index++;
    if (!pair) return NULL;

    PyObject *u = NULL;
    PyObject *v = NULL;
    int need_decref_uv = 0;
    if (PyTuple_CheckExact(pair) && PyTuple_Size(pair) == 2) {
        u = PyTuple_GetItem(pair, 0);
        v = PyTuple_GetItem(pair, 1);
    } else if (PyList_CheckExact(pair) && PyList_Size(pair) == 2) {
        u = PyList_GetItem(pair, 0);
        v = PyList_GetItem(pair, 1);
    } else {
        PyObject *tup = PySequence_Tuple(pair);
        if (!tup) return NULL;
        if (PyTuple_Size(tup) != 2) {
            Py_DECREF(tup);
            PyErr_SetString(PyExc_ValueError, "expected 2-tuple of nodes");
            return NULL;
        }
        u = PyTuple_GetItem(tup, 0);
        v = PyTuple_GetItem(tup, 1);
        Py_INCREF(u);
        Py_INCREF(v);
        Py_DECREF(tup);
        need_decref_uv = 1;
    }

    PyObject *adj_u = PyDict_GetItemWithError(adj, u);
    if (!adj_u) {
        if (!PyErr_Occurred()) PyErr_SetObject(PyExc_KeyError, u);
        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
        return NULL;
    }
    PyObject *adj_v = PyDict_GetItemWithError(adj, v);
    if (!adj_v) {
        if (!PyErr_Occurred()) PyErr_SetObject(PyExc_KeyError, v);
        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
        return NULL;
    }
    if (!PyDict_CheckExact(adj_u) || !PyDict_CheckExact(adj_v)) {
        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
        PyErr_SetString(PyExc_TypeError, "adjacency entry is not a dict");
        return NULL;
    }

    Py_ssize_t du = PyDict_Size(adj_u);
    Py_ssize_t dv = PyDict_Size(adj_v);
    PyObject *score = NULL;

    if (self->kind == 0) {
        /* jaccard_coefficient:
         *   union_size = len(set(G[u]) | set(G[v]))
         *   if union_size == 0: return 0  (exact int)
         *   return len(G._adj[u].keys() & G._adj[v].keys() - {u, v}) / union_size
         */
        if (du == 0 && dv == 0) {
            score = PyLong_FromLong(0);
        } else {
            PyObject *small = (du <= dv) ? adj_u : adj_v;
            PyObject *big = (du <= dv) ? adj_v : adj_u;
            Py_ssize_t pos = 0;
            PyObject *w = NULL;
            PyObject *dummy = NULL;
            Py_ssize_t raw_inter = 0;
            while (PyDict_Next(small, &pos, &w, &dummy)) {
                int has = PyDict_Contains(big, w);
                if (has < 0) {
                    if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                    return NULL;
                }
                if (has) raw_inter++;
            }
            Py_ssize_t union_size = du + dv - raw_inter;
            if (union_size == 0) {
                score = PyLong_FromLong(0);
            } else {
                Py_ssize_t common = raw_inter;
                if (raw_inter > 0) {
                    int u_self = PyDict_Contains(adj_u, u);
                    if (u_self < 0) {
                        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                        return NULL;
                    }
                    if (u_self) {
                        int u_in_v = PyDict_Contains(adj_v, u);
                        if (u_in_v < 0) {
                            if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                            return NULL;
                        }
                        if (u_in_v) common--;
                    }
                    int v_self = PyDict_Contains(adj_v, v);
                    if (v_self < 0) {
                        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                        return NULL;
                    }
                    if (v_self) {
                        int eq = (u == v) ? 1 : PyObject_RichCompareBool(u, v, Py_EQ);
                        if (eq < 0) {
                            if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                            return NULL;
                        }
                        if (!eq) {
                            int v_in_u = PyDict_Contains(adj_u, v);
                            if (v_in_u < 0) {
                                if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
                                return NULL;
                            }
                            if (v_in_u) common--;
                        }
                    }
                }
                score = PyFloat_FromDouble((double)common / (double)union_size);
            }
        }
    } else {
        /* preferential_attachment: G.degree(u) * G.degree(v), counting self-loops as 2. */
        int u_self = PyDict_Contains(adj_u, u);
        if (u_self < 0) {
            if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
            return NULL;
        }
        int v_self = PyDict_Contains(adj_v, v);
        if (v_self < 0) {
            if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
            return NULL;
        }
        int64_t deg_u = (int64_t)du + (u_self ? 1 : 0);
        int64_t deg_v = (int64_t)dv + (v_self ? 1 : 0);
        if (deg_u <= 1000000000LL && deg_v <= 1000000000LL) {
            score = PyLong_FromLongLong((long long)(deg_u * deg_v));
        } else {
            PyObject *pu = PyLong_FromLongLong((long long)deg_u);
            PyObject *pv = PyLong_FromLongLong((long long)deg_v);
            if (pu && pv) score = PyNumber_Multiply(pu, pv);
            Py_XDECREF(pu);
            Py_XDECREF(pv);
        }
    }

    if (!score) {
        if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
        return NULL;
    }
    PyObject *out = PyTuple_Pack(3, u, v, score);
    Py_DECREF(score);
    if (need_decref_uv) { Py_DECREF(u); Py_DECREF(v); }
    return out;
}

static PyType_Slot NxLinkPredIter_slots[] = {
    {Py_tp_dealloc, NxLinkPredIter_dealloc},
    {Py_tp_traverse, NxLinkPredIter_traverse},
    {Py_tp_clear, NxLinkPredIter_clear},
    {Py_tp_iter, PyObject_SelfIter},
    {Py_tp_iternext, NxLinkPredIter_next},
    {0, NULL}
};

static PyType_Spec NxLinkPredIter_spec = {
    .name = "_epona_core.NxLinkPredIter",
    .basicsize = sizeof(NxLinkPredIterObject),
    .flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    .slots = NxLinkPredIter_slots,
};

static PyObject *py_try_nx_link_prediction(PyObject *m, PyObject *args) {
    PyObject *adj = NULL;
    PyObject *ebunch = NULL;
    unsigned int kind = 0;
    if (!PyArg_ParseTuple(args, "OOI", &adj, &ebunch, &kind)) return NULL;
    ModuleState *st = PyModule_GetState(m);

    if (kind > 1 || !PyDict_CheckExact(adj)) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }
    int is_list = PyList_CheckExact(ebunch);
    int is_tuple = !is_list && PyTuple_CheckExact(ebunch);
    if (!is_list && !is_tuple) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    /* Even a failed dictionary probe can run user __eq__ or __hash__.
     * Decline custom keys before looking anything up, including collisions. */
    Py_ssize_t pos = 0;
    PyObject *key, *neighbors;
    while (PyDict_Next(adj, &pos, &key, &neighbors)) {
        if ((!PyLong_CheckExact(key) && !PyUnicode_CheckExact(key)) ||
            !PyDict_CheckExact(neighbors)) {
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
    }

    /* Eagerly validate every (u, v) in ebunch against adj, matching NetworkX _apply_prediction
     * exact NodeNotFound / unpacking exception timing. On any missing node or non-2-tuple,
     * return GUARD_FALLBACK so NetworkX produces the exact exception & traceback. */
    Py_ssize_t n = is_list ? PyList_Size(ebunch) : PyTuple_Size(ebunch);
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = is_list ? PyList_GetItem(ebunch, i) : PyTuple_GetItem(ebunch, i);
        if (!item || !PyTuple_CheckExact(item) || PyTuple_Size(item) != 2) {
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
        PyObject *u = PyTuple_GetItem(item, 0);
        PyObject *v = PyTuple_GetItem(item, 1);
        if ((!PyLong_CheckExact(u) && !PyUnicode_CheckExact(u)) ||
            (!PyLong_CheckExact(v) && !PyUnicode_CheckExact(v))) {
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
        PyObject *adj_u = PyDict_GetItemWithError(adj, u);
        if (!adj_u || !PyDict_CheckExact(adj_u)) {
            if (PyErr_Occurred()) PyErr_Clear();
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
        PyObject *adj_v = PyDict_GetItemWithError(adj, v);
        if (!adj_v || !PyDict_CheckExact(adj_v)) {
            if (PyErr_Occurred()) PyErr_Clear();
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
    }

    NxLinkPredIterObject *it = (NxLinkPredIterObject *)st->nx_link_pred_iter_alloc(
        st->nx_link_pred_iter_type, 0);
    if (!it) return NULL;
    Py_INCREF(adj);
    Py_INCREF(ebunch);
    it->adj = adj;
    it->ebunch = ebunch;
    it->index = 0;
    it->kind = (uint8_t)kind;
    it->is_list = (uint8_t)is_list;
    return (PyObject *)it;
}

static PyObject *limbs_to_pylong_u64(const uint64_t *limbs, int nlimbs, ModuleState *st) {
    int top = nlimbs - 1;
    while (top > 0 && limbs[top] == 0) top--;
    PyObject *acc = PyLong_FromUnsignedLongLong((unsigned long long)limbs[top]);
    if (!acc) return NULL;
    for (int i = top - 1; i >= 0; i--) {
        PyObject *shifted = PyNumber_Lshift(acc, st->shift_64);
        Py_DECREF(acc);
        if (!shifted) return NULL;
        if (limbs[i] != 0) {
            PyObject *lo = PyLong_FromUnsignedLongLong((unsigned long long)limbs[i]);
            if (!lo) { Py_DECREF(shifted); return NULL; }
            acc = PyNumber_Or(shifted, lo);
            Py_DECREF(shifted);
            Py_DECREF(lo);
            if (!acc) return NULL;
        } else {
            acc = shifted;
        }
    }
    return acc;
}

static PyObject *py_try_exact_float_ss(PyObject *m, PyObject *data) {
    ModuleState *st = PyModule_GetState(m);
    int is_list = PyList_CheckExact(data);
    int is_tuple = !is_list && PyTuple_CheckExact(data);
    if (!is_list && !is_tuple) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }
    Py_ssize_t n = is_list ? PyList_Size(data) : PyTuple_Size(data);
    if (n <= 0 || n > 1048576) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    double stack_buf[4096];
    double *buf = (n <= 4096) ? stack_buf : (double *)malloc((size_t)n * sizeof(double));
    if (!buf) return PyErr_NoMemory();

    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = is_list ? PyList_GetItem(data, i) : PyTuple_GetItem(data, i);
        if (!item || !PyFloat_CheckExact(item)) {
            if (buf != stack_buf) free(buf);
            Py_INCREF(st->guard_fallback);
            return st->guard_fallback;
        }
        buf[i] = PyFloat_AsDouble(item);
    }

    uint64_t num_limbs[4] = {0, 0, 0, 0};
    uint64_t sx_limbs[2] = {0, 0};
    uint8_t sx_neg = 0;
    int32_t e0 = 0;
    int ok = za_exact_float_ss(buf, (size_t)n, num_limbs, sx_limbs, &sx_neg, &e0);
    if (buf != stack_buf) free(buf);
    if (!ok) {
        Py_INCREF(st->guard_fallback);
        return st->guard_fallback;
    }

    PyObject *py_num = limbs_to_pylong_u64(num_limbs, 4, st);
    PyObject *py_sx = limbs_to_pylong_u64(sx_limbs, 2, st);
    if (py_sx && sx_neg) {
        PyObject *neg = PyNumber_Negative(py_sx);
        Py_DECREF(py_sx);
        py_sx = neg;
    }
    PyObject *py_e0 = PyLong_FromLong((long)e0);
    PyObject *py_n = PyLong_FromSsize_t(n);
    if (!py_num || !py_sx || !py_e0 || !py_n) {
        Py_XDECREF(py_num);
        Py_XDECREF(py_sx);
        Py_XDECREF(py_e0);
        Py_XDECREF(py_n);
        return NULL;
    }
    PyObject *out = PyTuple_Pack(4, py_num, py_sx, py_e0, py_n);
    Py_DECREF(py_num);
    Py_DECREF(py_sx);
    Py_DECREF(py_e0);
    Py_DECREF(py_n);
    return out;
}

extern PyObject *za_sliding_window_i64(PyObject *module, PyObject *seq_obj, PyObject *k_obj, int op);
extern PyObject *za_sliding_window_f64(PyObject *module, PyObject *seq_obj, PyObject *k_obj, int op);
extern PyObject *za_spatial_range_count_2d_i64(PyObject *module, PyObject *pts_obj, PyObject *qs_obj, PyObject *r2_obj);
extern PyObject *za_subset_zeta_i64(PyObject *module, PyObject *seq_obj);
extern PyObject *za_hamming_bytes(PyObject *module, PyObject *a_obj, PyObject *b_obj);
extern PyObject *za_edit_distance_bytes(PyObject *module, PyObject *a_obj, PyObject *b_obj);
extern PyObject *za_prefix_scan_affine_i64(PyObject *module, PyObject *seq_obj, int64_t scale, int64_t bias);
extern void za_hardware_caps(int *out_arch, int *out_vec_u8, int *out_vec_i64, int *out_l1_kib);

static PyObject *py_sliding_window_i64(PyObject *module, PyObject *args) {
    PyObject *seq = NULL, *k_obj = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "OOi", &seq, &k_obj, &op)) return NULL;
    return za_sliding_window_i64(module, seq, k_obj, op);
}

static PyObject *py_sliding_window_f64(PyObject *module, PyObject *args) {
    PyObject *seq = NULL, *k_obj = NULL;
    int op = 0;
    if (!PyArg_ParseTuple(args, "OOi", &seq, &k_obj, &op)) return NULL;
    return za_sliding_window_f64(module, seq, k_obj, op);
}

static PyObject *py_spatial_range_count_2d_i64(PyObject *module, PyObject *args) {
    PyObject *pts = NULL, *qs = NULL, *r2 = NULL;
    if (!PyArg_ParseTuple(args, "OOO", &pts, &qs, &r2)) return NULL;
    return za_spatial_range_count_2d_i64(module, pts, qs, r2);
}

static PyObject *py_subset_zeta_i64(PyObject *module, PyObject *arg) {
    return za_subset_zeta_i64(module, arg);
}

static PyObject *py_hamming_bytes(PyObject *module, PyObject *args) {
    PyObject *a = NULL, *b = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &b)) return NULL;
    return za_hamming_bytes(module, a, b);
}

static PyObject *py_edit_distance_bytes(PyObject *module, PyObject *args) {
    PyObject *a = NULL, *b = NULL;
    if (!PyArg_ParseTuple(args, "OO", &a, &b)) return NULL;
    return za_edit_distance_bytes(module, a, b);
}

static PyObject *py_prefix_scan_affine_i64(PyObject *module, PyObject *args) {
    PyObject *seq = NULL;
    long long scale = 1, bias = 0;
    if (!PyArg_ParseTuple(args, "OLL", &seq, &scale, &bias)) return NULL;
    return za_prefix_scan_affine_i64(module, seq, (int64_t)scale, (int64_t)bias);
}

static PyObject *py_hardware_caps(PyObject *module, PyObject *Py_UNUSED(ignored)) {
    (void)module;
    int arch = 0, vec_u8 = 16, vec_i64 = 2, l1_kib = 32;
    za_hardware_caps(&arch, &vec_u8, &vec_i64, &l1_kib);
    return Py_BuildValue("(iiii)", arch, vec_u8, vec_i64, l1_kib);
}

static PyMethodDef module_methods[] = {
    {"compile_schema", py_compile_schema, METH_VARARGS, "Compile recursive runtime schema descriptor."},
    {"compile_binary_schema", py_compile_binary_schema, METH_VARARGS, "Compile generalized binary layout descriptor."},
    {"try_unhex", py_try_unhex, METH_VARARGS, "SIMD guarded hex decoder."},
    {"try_hex_encode", za_try_hex_encode, METH_O, "Fast guarded hex encoder."},
    {"try_is_ascii", za_try_is_ascii, METH_O, "SIMD ASCII check."},
    {"try_count_byte", py_try_count_byte, METH_VARARGS, "SIMD byte counter."},
    {"try_xor_bytes", py_try_xor_bytes, METH_VARARGS, "SIMD repeating-key XOR (GIL-released for large buffers)."},
    {"try_byte_freq", za_try_byte_freq, METH_O, "256-bucket byte frequency histogram."},
    {"try_keccak256_bytes", za_try_keccak256_bytes, METH_O, "Zig Keccak-256 hash over bytes/bytearray."},
    {"try_keccak256_text", za_try_keccak256_text, METH_O, "Zig Keccak-256 hash over UTF-8 text."},
    {"try_keccak256_hexstr", za_try_keccak256_hexstr, METH_O, "Zig SIMD unhex + Keccak-256 over hex string."},
    {"try_to_checksum_address", za_try_to_checksum_address, METH_O, "Zig SIMD+Keccak EIP-55 checksum address formatter."},
    {"try_is_checksum_address", za_try_is_checksum_address, METH_O, "Zig SIMD+Keccak EIP-55 checksum validator."},
    {"try_rlp_encode", za_try_rlp_encode, METH_O, "Spec-exact Zig RLP encoder for bytes/list/tuple trees."},
    {"try_rlp_decode", py_try_rlp_decode, METH_VARARGS, "Spec-exact Zig RLP decoder."},
    {"try_abi_encode", py_try_abi_encode, METH_VARARGS, "Generalized Zig EVM ABI static+dynamic encoder."},
    {"try_abi_decode", py_try_abi_decode, METH_VARARGS, "Generalized Zig EVM ABI static+dynamic decoder."},
    {"try_sum_list", za_try_sum_list, METH_O, "Guarded homogeneous list sum (i64 overflow-checked / exact f64)."},
    {"try_sum_i64_seq", py_try_sum_i64_seq, METH_VARARGS, "Guarded list/tuple i64 sum loop."},
    {"_try_affine_range_sum", py_try_affine_range_sum, METH_VARARGS, NULL},
    {"make_affine_kernel", py_make_affine_kernel, METH_O, "Create direct C-ABI context-bound affine/floor-sum kernel capsule."},
    {"make_literal_byte_count_kernel", py_make_literal_byte_count_kernel, METH_O, NULL},
    {"make_poly_kernel", py_make_poly_kernel, METH_O, "Create direct C-ABI context-bound Faulhaber degree-2/3 polynomial range-sum kernel capsule."},
    {"make_recurrence_kernel", py_make_recurrence_kernel, METH_VARARGS, "Create direct C-ABI context-bound O(log n) 2-state linear recurrence kernel capsule."},
    {"make_convolve_kernel", py_make_convolve_kernel, METH_VARARGS, "Create direct C-ABI context-bound exact integer convolution/correlation kernel capsule."},
    {"_convolve_exact", py_convolve_exact, METH_VARARGS, "Exact integer polynomial convolution and cross-correlation (adaptive Direct/NTT/CRT)."},
    {"make_scan_rel_kernel", py_make_scan_rel_kernel, METH_VARARGS, "Create direct C-ABI scan/tree/relational/fused-materialization kernel capsule."},
    {"_prefix_scan_i64", py_prefix_scan_i64, METH_VARARGS, NULL},
    {"_range_queries_i64", py_range_queries_i64, METH_VARARGS, NULL},
    {"_monoid_reduce_i64", py_monoid_reduce_i64, METH_VARARGS, NULL},
    {"_groupby_i64", py_groupby_i64, METH_VARARGS, NULL},
    {"_fused_filter_map_i64", py_fused_filter_map_i64, METH_VARARGS, NULL},
    {"_fused_zip_affine_i64", py_fused_zip_affine_i64, METH_VARARGS, NULL},
    {"_sliding_window_i64", py_sliding_window_i64, METH_VARARGS, "O(n) monotone-deque sliding window sum/max/min over exact i64 sequence."},
    {"_sliding_window_f64", py_sliding_window_f64, METH_VARARGS, "O(n) monotone-deque sliding window max/min over finite f64 sequence."},
    {"_spatial_range_count_2d_i64", py_spatial_range_count_2d_i64, METH_VARARGS, "2D spatial grid radius range count over exact i64 points."},
    {"_subset_zeta_i64", py_subset_zeta_i64, METH_O, "Exact i64 subset zeta (SOS DP) butterfly transform."},
    {"_hamming_bytes", py_hamming_bytes, METH_VARARGS, "Bit-parallel SIMD Hamming distance over bytes/bytearray/ASCII str."},
    {"_edit_distance_bytes", py_edit_distance_bytes, METH_VARARGS, "Myers bit-parallel Levenshtein edit distance over bytes/ASCII str."},
    {"_prefix_scan_affine_i64", py_prefix_scan_affine_i64, METH_VARARGS, "Exact overflow-checked i64 affine prefix scan."},
    {"hardware_caps", py_hardware_caps, METH_NOARGS, "Return (arch, simd_u8_lanes, simd_i64_lanes, l1_kib) hardware profile."},
    {"try_parse_decimal", py_try_parse_decimal, METH_O, NULL},
    {"try_format_decimal", py_try_format_decimal, METH_O, NULL},
    {"json_parse_decimal", py_json_parse_decimal, METH_O, NULL},
    {"try_json_decimal_dump", py_try_json_decimal_dump, METH_VARARGS, NULL},
    {"decimal_counts", py_decimal_counts, METH_NOARGS, NULL},
    {"json_decimal_stats", py_json_decimal_stats, METH_NOARGS, NULL},
    {"json_decimal_diagnostics", py_json_decimal_diagnostics, METH_O, NULL},
    {"json_decimal_encode_skip", py_json_decimal_encode_skip, METH_O, NULL},
    {"vm_prepared_map", py_vm_prepared_map, METH_VARARGS, NULL},
    {"_set_rows_layout", py_set_rows_layout, METH_O, NULL},
    {"_set_pairs", py_set_pairs, METH_VARARGS, NULL},
    {"_set_batch", py_set_batch, METH_VARARGS, NULL},
    {"_set_choice", py_set_choice, METH_VARARGS, NULL},
    {"_record_step", py_record_step, METH_NOARGS, NULL},
    {"_aggregate_region", py_aggregate_region, METH_VARARGS, NULL},
    {"_set_region", py_set_region, METH_VARARGS, NULL},
    {"prepared_counts", py_prepared_counts, METH_NOARGS, NULL},
    {"make_vm_kernel", py_make_vm_kernel, METH_VARARGS, "Create direct C-ABI compiler-free Zig Typed-IR VM kernel capsule."},
    {"make_html_escape_capsule", py_make_html_escape_capsule, METH_VARARGS, "Create direct C-ABI SIMD HTML escape kernel capsule."},
    {"make_html_escaper", py_make_html_escaper, METH_VARARGS, "Create zero-Python-frame C HtmlEscaper callable."},
    {"try_nx_betweenness_unweighted", py_try_nx_betweenness_unweighted, METH_VARARGS, "Guarded Zig Brandes unweighted betweenness centrality over CSR."},
    {"try_nx_triangles", py_try_nx_triangles, METH_VARARGS, "Guarded Zig oriented-DAG triangle counting over CSR."},
    {"_dag_descendant_counts", py_dag_descendant_counts, METH_O, NULL},
    {"try_nx_dijkstra_length", py_try_nx_dijkstra_length, METH_VARARGS, "Guarded Zig binary-heap weighted Dijkstra shortest path lengths."},
    {"try_nx_link_prediction", py_try_nx_link_prediction, METH_VARARGS, "Guarded lazy C iterator for NetworkX jaccard_coefficient / preferential_attachment."},
    {"try_exact_float_ss", py_try_exact_float_ss, METH_O, "Exact dyadic u256 float sum-of-squared-deviations kernel for statistics._ss."},
    {"try_poly_range_sum", py_try_poly_range_sum, METH_VARARGS, "Exact Faulhaber degree<=3 polynomial range sum in i256."},
    {"try_linear_recurrence2", py_try_linear_recurrence2, METH_VARARGS, "Exact O(log n) 2-state linear recurrence fast doubling."},
    {"make_mod_ring", py_make_mod_ring, METH_O, "Create native-resident u256 Montgomery modular arithmetic ring."},
    {"wide_modpow", py_wide_modpow, METH_VARARGS, "Exact u256 Montgomery modular exponentiation."},
    {"wide_modinv", py_wide_modinv, METH_VARARGS, "Exact u256 binary extended GCD modular inverse."},
    {"wide_gcd", py_wide_gcd, METH_VARARGS, "Exact u256 binary Stein GCD."},
    {"wide_isqrt", py_wide_isqrt, METH_O, "Exact u256 integer square root."},
    {"try_sum_f64_loop", py_try_sum_f64_loop, METH_VARARGS, "Guarded list/tuple left-to-right f64 sum loop."},
    {"try_dot_list", py_try_dot_list, METH_VARARGS, "Guarded list dot product."},
    {"try_dot_i64_loop", py_try_dot_i64_loop, METH_VARARGS, "Guarded list/tuple i64 dot loop."},
    {"try_dot_f64_loop", py_try_dot_f64_loop, METH_VARARGS, "Guarded list/tuple f64 dot loop."},
    {"try_first_index_cmp_i64", py_try_first_index_cmp_i64, METH_VARARGS, "Streaming early-exit enumerate search."},
    {"try_count_cmp_i64", py_try_count_cmp_i64, METH_VARARGS, "Streaming i64 predicate count."},
    {"try_count_cmp_f64", py_try_count_cmp_f64, METH_VARARGS, "Streaming f64 predicate count."},
    {"try_minmax_i64_seq", py_try_minmax_i64_seq, METH_VARARGS, "Guarded list/tuple i64 min/max."},
    {"try_minmax_f64_seq", py_try_minmax_f64_seq, METH_VARARGS, "Guarded list/tuple f64 min/max (NaN-exact)."},
    {"try_count_byte_exact", py_try_count_byte_exact, METH_VARARGS, "SIMD exact byte equality count."},
    {"get_direct_kernel", py_get_direct_kernel, METH_O, "Return direct C-ABI ZigNativeFn PyCapsule for precompiled kernel."},
    {"try_fused_filter_affine_sum", py_try_fused_filter_affine_sum, METH_VARARGS, "Fused float filter+affine+sum."},
    {"try_fused_filter_affine_sum_i64", py_try_fused_filter_affine_sum_i64, METH_VARARGS, "Fused int filter+affine+sum."},
    {"try_affine_map_f64", py_try_affine_map_f64, METH_VARARGS, "Fused affine list transform."},
    {"try_mean_var_f64", py_try_mean_var_f64, METH_VARARGS, "Single-pass mean and variance."},
    {"try_buffer_dot_f64", py_try_buffer_dot_f64, METH_VARARGS, "Zero-copy buffer f64 dot product."},
    {"try_parallel_unhex_batch", py_try_parallel_unhex_batch, METH_VARARGS, "GIL-free parallel batch unhex."},
    {"validate_ascii_str", py_validate_ascii_str, METH_VARARGS, "Provenance-carrying ASCII str validation."},
    {"schema_filter_sum_f64", py_schema_filter_sum_f64, METH_VARARGS, "Fused dict-list filter + sum."},
    {NULL, NULL, 0, NULL}
};

static int module_exec(PyObject *module) {
    ModuleState *st = PyModule_GetState(module);
    g_core_module_ref = module;
    st->shift_64 = PyLong_FromLong(64);
    st->mask_64 = PyLong_FromUnsignedLongLong(UINT64_MAX);
    st->zero_int = PyLong_FromLong(0);
    st->guard_fallback = PyObject_CallNoArgs((PyObject *)&PyBaseObject_Type);
    st->str_dict = PyUnicode_InternFromString("__dict__");
    st->str_fields_set = PyUnicode_InternFromString("__pydantic_fields_set__");
    st->str_extra = PyUnicode_InternFromString("__pydantic_extra__");
    st->str_private = PyUnicode_InternFromString("__pydantic_private__");
    if (!st->shift_64 || !st->mask_64 || !st->zero_int || !st->guard_fallback ||
        !st->str_dict || !st->str_fields_set || !st->str_extra || !st->str_private) return -1;

    PyObject *bases = PyTuple_Pack(1, (PyObject *)&PyUnicode_Type);
    if (!bases) return -1;
    st->verified_str_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &VerifiedStr_spec, bases);
    Py_DECREF(bases);
    if (!st->verified_str_type) return -1;

    st->schema_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &Schema_spec, NULL);
    st->bin_schema_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &BinarySchema_spec, NULL);
    st->lazy_record_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &LazyRecord_spec, NULL);
    st->modring_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &WideModRing_spec, NULL);
    st->html_escaper_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &HtmlEscaper_spec, NULL);
    st->nx_link_pred_iter_type = (PyTypeObject *)PyType_FromModuleAndSpec(module, &NxLinkPredIter_spec, NULL);
    if (!st->schema_type || !st->bin_schema_type || !st->lazy_record_type ||
        !st->modring_type || !st->html_escaper_type || !st->nx_link_pred_iter_type) return -1;

    st->schema_alloc = (allocfunc)PyType_GetSlot(st->schema_type, Py_tp_alloc);
    st->bin_schema_alloc = (allocfunc)PyType_GetSlot(st->bin_schema_type, Py_tp_alloc);
    st->lazy_record_alloc = (allocfunc)PyType_GetSlot(st->lazy_record_type, Py_tp_alloc);
    st->modring_alloc = (allocfunc)PyType_GetSlot(st->modring_type, Py_tp_alloc);
    st->html_escaper_alloc = (allocfunc)PyType_GetSlot(st->html_escaper_type, Py_tp_alloc);
    st->nx_link_pred_iter_alloc = (allocfunc)PyType_GetSlot(st->nx_link_pred_iter_type, Py_tp_alloc);

    if (PyModule_AddObjectRef(module, "GUARD_FALLBACK", st->guard_fallback) < 0) return -1;
    if (PyModule_AddObjectRef(module, "_RANGE_TYPE", (PyObject *)&PyRange_Type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "VerifiedStr", (PyObject *)st->verified_str_type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "Schema", (PyObject *)st->schema_type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "BinarySchema", (PyObject *)st->bin_schema_type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "LazyRecord", (PyObject *)st->lazy_record_type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "WideModRing", (PyObject *)st->modring_type) < 0) return -1;
    if (PyModule_AddObjectRef(module, "HtmlEscaper", (PyObject *)st->html_escaper_type) < 0) return -1;
    return 0;
}

static void module_free(void *module_ptr) {
    if (g_core_module_ref == (PyObject *)module_ptr) {
        g_core_module_ref = NULL;
    }
    ModuleState *st = PyModule_GetState((PyObject *)module_ptr);
    if (st) {
        Py_CLEAR(st->shift_64);
        Py_CLEAR(st->mask_64);
        Py_CLEAR(st->zero_int);
        Py_CLEAR(st->guard_fallback);
        Py_CLEAR(st->str_dict);
        Py_CLEAR(st->str_fields_set);
        Py_CLEAR(st->str_extra);
        Py_CLEAR(st->str_private);
        Py_CLEAR(st->verified_str_type);
        Py_CLEAR(st->schema_type);
        Py_CLEAR(st->bin_schema_type);
        Py_CLEAR(st->lazy_record_type);
        Py_CLEAR(st->modring_type);
        Py_CLEAR(st->html_escaper_type);
        Py_CLEAR(st->nx_link_pred_iter_type);
    }
    za_deinit_pools();
}

static PyModuleDef_Slot module_slots[] = {
    {Py_mod_exec, module_exec},
    {0, NULL}
};

static struct PyModuleDef module_def = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_epona_core",
    .m_doc = "Portable CPython 3.11+ Limited API core runtime for epona powered by Zig.",
    .m_size = sizeof(ModuleState),
    .m_methods = module_methods,
    .m_slots = module_slots,
    .m_free = module_free,
};

PyMODINIT_FUNC PyInit__epona_core(void) {
    return PyModuleDef_Init(&module_def);
}
