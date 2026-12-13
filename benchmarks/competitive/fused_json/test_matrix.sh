#!/usr/bin/env bash
set -eu
R=benchmarks/competitive/results/fused-json
# An explicit ZIG override disables the persistent manifest by design.
export PATH="$(dirname "$ZIG"):$PATH" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
unset ZIG
for v in 12 14 11 13 15; do
    export PYTHONPATH="$PWD/src:/tmp/fj-deps$v"
    "$W/c$v/bin/python" -m pytest -o addopts='' -q --tb=short -rs tests > "/tmp/fj-final$v" 2>&1
    tail -1 "/tmp/fj-final$v"
    gzip -nc "/tmp/fj-final$v" > "$R/tests-$v.txt.gz"
done
