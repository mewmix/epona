#ifndef EPONA_SET_ROWS_H
#define EPONA_SET_ROWS_H

#include <stdint.h>

#define EPONA_SET_ROWS_CAPSULE "epona.set_rows.v1"
#define EPONA_SET_ROWS_BUDGET (32u * 1024u * 1024u)

/* The hook owns this payload. The limited-ABI core sees only numbers. */
typedef struct {
    size_t rows, universe, members, words;
    uint32_t *offsets;
    uint32_t *ids;
    uint64_t *dense;
} EponaSetRows;

#endif
