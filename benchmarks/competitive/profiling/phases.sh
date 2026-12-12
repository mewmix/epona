#!/bin/bash
set -eu
C=$(realpath benchmarks/competitive)
B="$C/results/workload-frontier"
export PATH="$W/ape/bin:$PATH" PYTHONPATH="$C/frontier:$W/compiled" FRONTIER_RESULT="$W/phases.json"
cd "$W/compiled"
for mode in wall cpu; do
    for task in script foundry; do
        "$W/ape/bin/python" "$C/profiling/phases.py" "$task" "$mode" "$B/$task-$mode.json.gz"
    done
done
