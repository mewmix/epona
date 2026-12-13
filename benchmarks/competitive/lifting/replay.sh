#!/usr/bin/env bash
# Replay on prepared worktrees. Keep the original algebraic evidence intact.
set -euo pipefail
cd "$(dirname "$0")/../../.."
export W=${W:-/tmp/wf} BASE=${BASE:-/tmp/sl-base} FRONTIER=${FRONTIER:-/tmp/af-frontier}
export CPU=${CPU:-0} PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export ZIG=${ZIG:-$(echo "$W"/c12/lib/python*/site-packages/ziglang/zig)}
b=benchmarks/competitive
d=$b/results/lifting
h=$b/lifting
py=$W/c12/bin/python
mkdir -p "$d"
work=$(mktemp -d)
mkdir -p "$work/$b/results/algebraic"
ln -s "$PWD/src" "$work/src"
cp "$b"/{algebraic_qualification,algebraic_tiny,indexed_aggregation}.py "$work/$b/"
"$ZIG" build-lib -dynamic -O ReleaseFast "$b/algebraic_reference.zig" -femit-bin=/tmp/algebraic.so
gcc -shared -O3 -fPIC -Inative -I"$("$py" -c 'import sysconfig;print(sysconfig.get_path("include"))')" \
    "$h/prepare.c" -o /tmp/sl-prepare.so
"$py" "$h/attribute.py"
"$py" "$h/discovery.py"
"$W/ape/bin/python" "$h/discovery.py" eth
PYTHONPATH=src "$py" "$h/domains.py"
PYTHONPATH=src OPENBLAS_NUM_THREADS=1 "$py" "$h/graphs.py" > "$d/graphs.json"
PYTHONPATH=src taskset -c "$CPU" "$W/ape/bin/python" "$h/widths.py" > "$d/widths.json"
"$py" "$h/upstream.py"
"$py" "$h/upstream.py" negative
for v in 11 12 13 14 15; do
    interpreter=$W/c$v/bin/python
    PYTHONPATH=src "$interpreter" -m pytest -q -o addopts='' --tb=short -rs \
        tests/test_{semantic_lifting,aggregation,admission,affine_range_sum,affine_floor_sum,ir_vm_and_math,set_algebra,semantics_guards,eval_hook,guarded_lookup,unboxed_regions,prepared_integration,scalar_evolution_integration}.py \
        | gzip -nc > "$d/tests-$v.txt.gz"
    "$interpreter" "$work/$b/algebraic_qualification.py" 7
    cp "$work/$b/results/algebraic/panel-$v.jsonl.gz" "$d/"
    PYTHONPATH=src "$interpreter" "$b/algebraic_qualification.py" attribution > "$d/attribution-$v.json"
    if [[ "$v" == 12 || "$v" == 14 ]]; then
        "$interpreter" "$work/$b/algebraic_tiny.py"
        cp "$work/$b/results/algebraic/tiny-$v.jsonl.gz" "$d/"
        "$interpreter" "$h/controls.py"
        taskset -c "$CPU" "$interpreter" "$b/indexed_aggregation.py" --moments \
            --baseline-src "$BASE/src" --blocks 7 --output "$work/control.json"
        gzip -nc "$work/control.json" > "$d/controls-$v.json.gz"
    fi
done
PYTHONPATH=/tmp/sl-mpl OPENBLAS_NUM_THREADS=1 taskset -c "$CPU" "$py" "$b/indexed_aggregation.py" \
    --baseline-src "$BASE/src" --blocks 7 --output "$work/indexed.json"
gzip -nc "$work/indexed.json" > "$d/indexed.json.gz"
"$py" "$h/panels.py" independent
"$py" "$h/panels.py" ape
"$py" "$h/verify.py"
