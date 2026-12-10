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
