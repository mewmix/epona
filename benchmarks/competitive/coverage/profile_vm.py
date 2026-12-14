"""Sample process CPU PCs in a single-threaded disposable optimized debug build."""
import collections
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time

import epona
import holdout
import portfolio

sampler = ctypes.CDLL(sys.argv[1])
if len(sys.argv) > 3:
    for name in sys.argv[2:]:
        subprocess.run([sys.executable, __file__, sys.argv[1], name], check=True)
    sys.exit()
for case in sys.argv[2:]:
    rt = epona.install(enable_zig_jit=False, enable_disk_cache=False, enable_object_vm=True)
    fn, args = (portfolio if case.startswith("pyperf_") else holdout).setup(case)
    for _ in range(10):
        fn(*args)
    sampler.begin()
    start = time.process_time()
    while time.process_time() - start < 4:
        fn(*args)
    ptr = ctypes.POINTER(ctypes.c_size_t)()
    n = sampler.finish(ctypes.byref(ptr))
    stats = epona.hook._ovm_stats()
    epona.uninstall()
    files = collections.Counter()
    offsets = collections.Counter()
    for line in Path("/proc/self/maps").read_text().splitlines():
        region, perm, offset, _, _, *path = line.split()
        if "x" not in perm or not path:
            continue
        lo, hi = (int(a, 16) for a in region.split("-"))
        for pc in ptr[:n]:
            if lo <= pc < hi:
                files[Path(path[0]).name] += 1
                if "_epona_hook" in path[0]:
                    offsets[hex(pc - lo + int(offset, 16))] += 1
    locations = collections.Counter()
    if offsets:
        lines = subprocess.check_output(["addr2line", "-fe", epona.hook.__file__, *offsets],
                                        text=True).splitlines()
        for addr, func, line in zip(offsets, lines[::2], lines[1::2], strict=True):
            locations[func + " " + Path(line).name] += offsets[addr]
    print(json.dumps(dict(case=case, samples=n, modules=files, hook=locations, stats=stats)), flush=True)
