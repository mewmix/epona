#!/usr/bin/env bash
set -eu
D=benchmarks/competitive/json_feasibility
F=benchmarks/competitive/fused_json
v=native/vendor/simdjson
g++ -std=c++17 -O3 -fPIC -fvisibility=hidden -DSIMDJSON_EXCEPTIONS=0 -c "$v/simdjson.cpp" -o /tmp/fj-simd.o
g++ -std=c++17 -O3 -DSIMDJSON_EXCEPTIONS=0 -I"$v" "$F/parse.cpp" /tmp/fj-simd.o -o /tmp/fj-parse
"$ZIG" build-exe -O ReleaseFast -lc --dep zimdjson -Mroot="$F/zimd.zig" -Mzimdjson=/tmp/fj-zimdjson/src/zimdjson.zig -femit-bin=/tmp/fj-zimd
"$ZIG" build-exe -O ReleaseFast -lc -mcpu=baseline "$D/zig_reference.zig" -femit-bin=/tmp/fj-std
EPONA_JSON_CORPORA=/tmp/fj-data PYTHONPATH=/tmp/fj-comp "$W/c12/bin/python" "$F/select_parser.py"
