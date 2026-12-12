#!/bin/bash
set -eu
for name in c12 c14; do
    status=0
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$W/$name-src" "$W/$name/bin/python" -m pytest -o addopts='' -q tests/test_admission.py tests/test_aggregation.py tests/test_unboxed_regions.py >"$B/tests-$name.txt" 2>&1 || status=$?
    sed -i "s/[[:space:]]*$//" "$B/tests-$name.txt"
    echo "$name $status"
    tail -1 "$B/tests-$name.txt"
done
