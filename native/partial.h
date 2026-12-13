#ifndef EPONA_PARTIAL_H
#define EPONA_PARTIAL_H

/* Separate capsule kind. A snapshot is never a Python return value. */
#define EPONA_PREFIX_CAP "epona.vm_prefix.v1"
#define EPONA_PREFIX_OUTPUTS 16
typedef struct {
    int (*run)(const void *, const uint64_t *, uint64_t *);
    const void *program;
    unsigned int resume_byte;
    unsigned int inputs;
    unsigned int outputs;
} EponaPrefix;
#endif
