"""Estimate CPU residency in the two Epona DSOs in a disposable Linux worker."""
import ctypes
from pathlib import Path
import time


def sample(library, fn, args):
    sampler = ctypes.CDLL(library)
    ptr = ctypes.POINTER(ctypes.c_size_t)()
    count = 0
    clock = time.process_time_ns
    sampler.begin()
    start = clock()
    while clock() - start < 250_000_000:
        fn(*args)
        count += 1
    elapsed = clock() - start
    n = sampler.finish(ctypes.byref(ptr))
    if not n:
        raise RuntimeError("no profiling samples")
    counts = dict(core=0, hook=0)
    for line in Path('/proc/self/maps').read_text().splitlines():
        region, perms, _, _, _, *path = line.split()
        if 'x' not in perms or not path:
            continue
        lo, hi = (int(x, 16) for x in region.split('-'))
        for module in counts:
            if Path(path[0]).name.startswith('_epona_' + module + '.'):
                counts[module] += sum(lo <= pc < hi for pc in ptr[:n])
    return dict(samples=n, profile_calls=count, profile_cpu_ns=elapsed, **counts)
