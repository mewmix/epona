#ifndef EPONA_JSON_BRIDGE_H
#define EPONA_JSON_BRIDGE_H
#include <Python.h>
#include "aggregate.h"
#define EP_JSON_MIN 2048
#define EP_JSON_MAX (8 << 20)

#ifdef __cplusplus
extern "C" {
#endif
/* All entry points hold the GIL. No parser-owned memory crosses this ABI.
 * A rejected document must be replayed by the original Python scanner. */
PyObject *ep_json_validate(PyObject *, PyObject *);
PyObject *ep_json_provider(PyObject *, PyObject *);
PyObject *ep_json_scanner(PyObject *, PyObject *);
PyObject *ep_json_stats(PyObject *, PyObject *);
#ifdef __cplusplus
}
#endif
#endif
