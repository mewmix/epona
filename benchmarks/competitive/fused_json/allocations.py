"""Diagnostic allocation events. Do not use instrumented times."""
import gc
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from campaign import MATH, fixture, OUT


def sample(case, mode):
    import memray
    if mode in ("fused", "decode"):
        import epona
        rt = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    else:
        rt = None
    fn, args, *_ = fixture(case, mode)
    expected = fn(*args)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)/"alloc.bin"
        tracker = memray.Tracker(path, trace_python_allocators=True)
        gc.collect()
        before = epona.hook._json_stats() if rt else {}
        with tracker:
            actual = fn(*args)
        after = epona.hook._json_stats() if rt else {}
        assert actual == expected
        if rt:
            rt.uninstall()
        count = size = python = 0
        with memray.FileReader(path) as reader:
            for record in reader.get_allocation_records():
                if record.size:
                    count += 1
                    size += record.size
                    python += memray.AllocatorType(record.allocator).name.startswith("PYMALLOC")
        return dict(case=case,mode=mode,events=count,bytes=size,python_events=python,
                    native={k:after[k]-v for k,v in before.items()},memray=memray.__version__)


if __name__ == "__main__":
    if len(sys.argv)>1:
        print(json.dumps(sample(*sys.argv[1:])))
    else:
        with (OUT/"allocations.jsonl").open("w") as log:
            for name in MATH:
                for mode in ("stock","fast","decode","fused"):
                    env = dict(os.environ,EPONA_SIMD_JSON={"decode":"decode","fused":"1"}.get(mode,""))
                    print(subprocess.check_output([sys.executable,__file__,name,mode],env=env,text=True).strip(),
                          file=log,flush=True)
