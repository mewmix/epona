#!/bin/bash
set -eu
C=$(realpath benchmarks/competitive)
for spec in c12:stock c12:pre c12:jit c14:stock c14:pre c14:jit c14:cinder pp:pypy; do
    name=${spec%:*}
    PYTHONPATH="$C/frontier:$W/$name-src" "$W/$name/bin/python" "$C/profiling/spectral.py" "${spec#*:}"
done >"$C/results/workload-frontier/spectral.jsonl"
