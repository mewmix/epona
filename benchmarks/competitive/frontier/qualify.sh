#!/bin/bash
set -eu
F=benchmarks/competitive/frontier
B=benchmarks/competitive/results/workload-frontier
mkdir -p "$B" "$W/bin"
gcc benchmarks/competitive/perf_probe.c -o "$W/bin/probe"
{
    uname -srmo
    grep -m1 'model name' /proc/cpuinfo
    taskset -pc $$
    cat /sys/fs/cgroup/{cpu,memory}.max
    gcc --version | head -1
    uv --version
    "$W/bin/probe"
    "$W/home/.solcx/solc-v0.8.28" --version
    "$W/bin/anvil" --version
    sha256sum "$W/home/.solcx/solc-v0.8.28" "$W/bin/anvil"
} >"$B/host.txt"
for spec in c12:stock c12:pre c12:jit c14:stock c14:pre c14:jit c14:cinder pp:pypy; do
    name=${spec%:*}
    PYTHONPATH="$W/$name-src" "$W/$name/bin/python" "$F/engine.py" "${spec#*:}"
done >"$B/activation.jsonl"
