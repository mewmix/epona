"""Activate a wheel in an unmodified pyperformance worker when requested."""

import os
from pathlib import Path
import sys


if (
    os.environ.get("EPONA_COMPETITIVE_ACTIVE") == "1"
    and Path(sys.argv[0]).name == "run_benchmark.py"
    and Path(sys.argv[0]).parent.name.startswith("bm_")
):
    import atexit
    import json

    import epona

    if not (epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE):
        raise SystemExit("Epona wheel extensions are unavailable in the benchmark worker")
    runtime = epona.install(enable_zig_jit=False)
    if "--worker" in sys.argv and os.environ.get("EPONA_COMPETITIVE_TELEMETRY"):
        target = Path(os.environ["EPONA_COMPETITIVE_TELEMETRY"]) / f"{os.getpid()}.json"

        @atexit.register
        def record():
            target.write_text(json.dumps({
                "workload": Path(sys.argv[0]).parent.name,
                "telemetry": runtime.stats(),
            }))


if (os.environ.get("FRONTIER_ENGINE") and "--worker" in sys.argv
        and Path(sys.argv[0]).name == "run_benchmark.py"):
    import atexit
    import json
    import resource
    import time
    import engine

    mode = os.environ["FRONTIER_ENGINE"]
    runtime, elapsed = engine.start(mode)

    @atexit.register
    def frontier_record():
        info = dict(pid=os.getpid(), mode=mode, bootstrap=elapsed,
                    stats=engine.report(mode, runtime), cpu=time.process_time(),
                    thread=time.thread_time(), rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        Path(os.environ["FRONTIER_SIDECAR"]).write_text(json.dumps(info))
