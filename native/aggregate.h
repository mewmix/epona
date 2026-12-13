#ifndef EPONA_AGGREGATE_H
#define EPONA_AGGREGATE_H

/* Private GIL-held hook/core bridge. Only the hook inspects container storage.
 * Keep the operation order in sync with aggregation.py and aggregation.zig. */
#define EPONA_AGGREGATE_PROVIDER "epona.aggregate_provider.v4"
enum { AG_EQ, AG_LT, AG_LE, AG_GT, AG_GE, AG_WINDOW, AG_PRODUCT, AG_ADD, AG_QUADRATIC, AG_PIECE, AG_VECTOR, AG_DISTANCE, AG_INVERSIONS, AG_OVERLAP, AG_GROUP, AG_SEMI, AG_ANTI };
enum { AG_PAIRS = 1, AG_COUNT = 2, AG_SCALAR = 4, AG_ZIP = 8, AG_SINGLE = 16, AG_DELTA = 32, AG_FIELD = 64 };
typedef struct EponaAggregate {
    size_t n, m, groups;
    int64_t *keys, *values, *queries, *upper;
    /* Optional bounded streaming input for the existing quadratic projection. */
    void (*fold)(struct EponaAggregate *, size_t);
    uint64_t first[4], second[4];
    int squares, streaming;
} EponaAggregate;

typedef struct {
    int (*prepare)(PyObject *, PyObject *, PyObject *, int, int, EponaAggregate *);
} EponaAggregateProvider;
#endif
