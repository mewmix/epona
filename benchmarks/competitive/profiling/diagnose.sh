#!/bin/bash
set -eu
C=$(realpath benchmarks/competitive)
F="$C/frontier"
B="$C/results/workload-frontier"
for spec in c12:pre c14:pre c14:cinder; do
    name=${spec%:*}
    PYTHONPATH="$F:$W/$name-src" "$W/$name/bin/python" "$C/profiling/probe.py" "${spec#*:}"
done >"$B/profiler-interference.jsonl"
objdump -d --disassemble=za_try_keccak256_bytes "$W"/c12-src/epona/_epona_core*.so | gzip -n >"$B/keccak.asm.gz"
cd "$W/compiled"
export PYTHONPATH="$F:$W/c12-src:$PWD" FRONTIER_RESULT="$W/diagnostic-state.json"
"$W/c12/bin/py-spy" record -r 100 -o "$W/ape.svg" -- "$W/ape/bin/python" "$F/bench.py" worker ape-script pre "$B/sampled.json"
gzip -nc "$W/ape.svg" >"$B/ape.svg.gz"
"$W/ape/bin/python" "$C/profiling/boundaries.py" "$B/boundaries.json"
