/* Representation planning for the abi3 set batch bridge. Costs are estimates
 * in nanoseconds calibrated against complete local batches. */
enum SetRepresentation { SET_AUTO, SET_DENSE, SET_SPARSE, SET_MIXED, SET_INVERTED, SET_HYBRID };

typedef struct {
    int selected;
    size_t words, mixed_rows, dense_bytes, mixed_bytes;
    double dense_cost, sparse_cost, mixed_cost;
} SetChoice;

static size_t set_row_size(const EponaSetRows *rows, size_t i) {
    return rows->offsets[i + 1] - rows->offsets[i];
}

static int set_prefers_dense(size_t members, size_t words) {
    return members >= 16 && members >= words / 4;
}

static unsigned set_log2(size_t value) {
    unsigned log = 0;
    while (value > 1) { value >>= 1; log++; }
    return log;
}

static double sparse_pair_cost(size_t a, size_t b) {
    size_t small = a < b ? a : b;
    size_t large = a < b ? b : a;
    if (!small) return 0;
    if (large / small >= 8) return 2.0 * small * (2 + set_log2(large / small));
    return 2.0 * (small + large);
}

static SetChoice choose_set_representation(const EponaSetRows *rows, const SetPairPlan *pairs) {
    SetChoice choice = {0};
    choice.words = ((rows->universe + 127) / 128) * 2;
    choice.dense_bytes = rows->rows * choice.words * sizeof(uint64_t);
    size_t mixed_dense_members = 0;
    double sparse_build = 0, mixed_sort = 0;
    for (size_t i = 0; i < rows->rows; i++) {
        size_t n = set_row_size(rows, i);
        double sort_cost = 2.0 * n * set_log2(n);
        sparse_build += sort_cost;
        if (set_prefers_dense(n, choice.words)) {
            choice.mixed_rows++;
            mixed_dense_members += n;
        } else {
            mixed_sort += sort_cost;
        }
    }
    choice.mixed_bytes = choice.mixed_rows * choice.words * sizeof(uint64_t);
    // Avoid calculating an estimate per operation for long or repeated plans.
    size_t samples = pairs->count < 128 ? pairs->count : 128;
    double sparse = 0, mixed = 0;
#if defined(__aarch64__) || defined(_M_ARM64)
    double word_cost = 0.18;
#else
    double word_cost = 0.40;
#endif
    double dense = choice.words * word_cost * (choice.dense_bytes > 512 * 1024 ? 2 : 1);
    double mixed_dense = choice.words * word_cost * (choice.mixed_bytes > 512 * 1024 ? 2 : 1);
    for (size_t i = 0; i < samples; i++) {
        const SetPair *pair = &pairs->pairs[i * pairs->count / samples];
        size_t a = set_row_size(rows, pair->a), b = set_row_size(rows, pair->b);
        double cost = sparse_pair_cost(a, b);
        sparse += cost;
        int da = set_prefers_dense(a, choice.words), db = set_prefers_dense(b, choice.words);
        if (da && db) mixed += mixed_dense;
        else if (da || db) mixed += 1.5 * (da ? b : a);
        else mixed += cost;
    }
    double reuse = samples ? (double)pairs->count / samples : 0;
    double output = 12.0 * pairs->count;
    choice.dense_cost = rows->members + choice.dense_bytes * 0.08 + pairs->count * dense + output;
    choice.sparse_cost = sparse_build + reuse * sparse + output;
    choice.mixed_cost = mixed_sort + mixed_dense_members + choice.mixed_bytes * 0.08 + reuse * mixed +
                        output + 6.0 * pairs->count + 0.7 * rows->members;
    choice.selected = SET_SPARSE;
    double best = choice.sparse_cost;
    if (choice.dense_bytes <= EPONA_SET_ROWS_BUDGET && choice.dense_cost < best) {
        choice.selected = SET_DENSE;
        best = choice.dense_cost;
    }
    if (choice.mixed_rows > 0 && choice.mixed_rows < rows->rows &&
        choice.mixed_bytes <= EPONA_SET_ROWS_BUDGET && choice.mixed_cost < best)
        choice.selected = SET_MIXED;
    return choice;
}

extern void epona_sort_set_rows(uint32_t *, const uint32_t *, const uint32_t *, size_t);
extern void epona_adaptive_set_batch(const uint32_t *, const uint32_t *, const uint64_t *, size_t,
                                     const uint32_t *, const SetPair *, size_t, uint32_t *, int);
extern int epona_set_gram(const uint32_t *, const uint32_t *, size_t, size_t,
                          const SetPair *, size_t, uint32_t *, int, double);

static int plan_set_gram(const EponaSetRows *rows, const SetPairPlan *pairs, const SetChoice *choice,
                        uint32_t *out, int mode) {
    double best = choice->selected == SET_DENSE ? choice->dense_cost :
                  choice->selected == SET_MIXED ? choice->mixed_cost : choice->sparse_cost;
    return epona_set_gram(rows->ids, rows->offsets, rows->rows, rows->universe,
                          pairs->pairs, pairs->count, out, mode, best - 12.0 * pairs->count);
}

static int execute_adaptive_batch(const EponaSetRows *rows, const SetPairPlan *pairs,
                                  uint32_t *out, int op, int mode, int vector) {
    SetChoice choice = choose_set_representation(rows, pairs);
    if (op == 0 && (mode == SET_AUTO || mode >= SET_INVERTED)) {
        if (plan_set_gram(rows, pairs, &choice, out, mode)) return 1;
        if (mode >= SET_INVERTED) return 0;
    }
    if (mode == SET_AUTO) mode = choice.selected;
    size_t dense_bytes = mode == SET_DENSE ? choice.dense_bytes : mode == SET_MIXED ? choice.mixed_bytes : 0;
    if (dense_bytes > EPONA_SET_ROWS_BUDGET) return 0;
    uint64_t *dense = PyMem_Calloc(dense_bytes / sizeof(uint64_t), sizeof(uint64_t));
    uint32_t *index = NULL, *ids = NULL;
    int status = -1;
    if (!dense) goto done;
    if (mode != SET_DENSE) {
        index = PyMem_Malloc(rows->rows * sizeof(*index));
        ids = PyMem_Malloc(rows->members * sizeof(*ids));
        if (!index || !ids) goto done;
        memcpy(ids, rows->ids, rows->members * sizeof(*ids));
    }
    size_t dense_rows = 0;
    for (size_t i = 0; i < rows->rows; i++) {
        int is_dense = mode == SET_DENSE || (mode == SET_MIXED && set_prefers_dense(set_row_size(rows, i), choice.words));
        if (index) index[i] = is_dense ? (uint32_t)dense_rows : UINT32_MAX;
        if (!is_dense) continue;
        uint64_t *row = dense + dense_rows++ * choice.words;
        for (size_t j = rows->offsets[i]; j < rows->offsets[i + 1]; j++) {
            uint32_t id = rows->ids[j];
            row[id >> 6] |= UINT64_C(1) << (id & 63);
        }
    }
    if (mode == SET_DENSE) {
        epona_dense_set_batch(dense, rows->rows, choice.words, rows->offsets, pairs->pairs,
                              pairs->count, out, op, vector);
    } else {
        epona_sort_set_rows(ids, rows->offsets, index, rows->rows);
        epona_adaptive_set_batch(ids, rows->offsets, dense, choice.words, index, pairs->pairs,
                                 pairs->count, out, op);
    }
    status = 1;
done:
    PyMem_Free(ids);
    PyMem_Free(index);
    PyMem_Free(dense);
    if (status < 0) PyErr_NoMemory();
    return status;
}

static PyObject *py_set_choice(PyObject *m, PyObject *args) {
    (void)m;
    PyObject *snapshot, *pair_capsule;
    int op = 0;
    if (!PyArg_ParseTuple(args, "OO|i:_set_choice", &snapshot, &pair_capsule, &op)) return NULL;
    const EponaSetRows *rows = PyCapsule_GetPointer(snapshot, EPONA_SET_ROWS_CAPSULE);
    if (!rows) return NULL;
    const SetPairPlan *pairs = PyCapsule_GetPointer(pair_capsule, SET_PAIRS_CAPSULE);
    if (!pairs) return NULL;
    if (rows->rows != pairs->rows) {
        PyErr_SetString(PyExc_ValueError, "mismatched set and pair counts");
        return NULL;
    }
    const SetChoice choice = choose_set_representation(rows, pairs);
    int selected = choice.selected;
    if (op == 0 && rows->ids) {
        int gram = plan_set_gram(rows, pairs, &choice, NULL, SET_AUTO);
        if (gram) selected = gram;
    }
    const char *label = selected == SET_DENSE ? "dense" : selected == SET_MIXED ? "mixed" :
                        selected == SET_INVERTED ? "inverted" : selected == SET_HYBRID ? "hybrid" : "sparse";
    const char *backend = "Zig sparse merge/gallop";
    if (selected == SET_INVERTED) {
        backend = "Zig inverted incidence accumulation";
    } else if (rows->dense || selected != SET_SPARSE) {
#if defined(__aarch64__) || defined(_M_ARM64)
        backend = "Zig ARM64 NEON";
#elif defined(__x86_64__) || defined(_M_X64)
        backend = "Zig x86-64 SSE2";
#else
        backend = "Zig portable word operations";
#endif
    }
    return Py_BuildValue("{s:s,s:s,s:d,s:d,s:d,s:n,s:n}", "representation", rows->dense ? "dense" : label,
                         "native_backend", backend,
                         "dense_estimated_ns", choice.dense_cost, "sparse_estimated_ns", choice.sparse_cost,
                         "mixed_estimated_ns", choice.mixed_cost, "dense_bytes", (Py_ssize_t)choice.dense_bytes,
                         "mixed_bytes", (Py_ssize_t)choice.mixed_bytes);
}
