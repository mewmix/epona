#!/usr/bin/env bash
# Run after an ordinary native build for this Python version (reuse abi3 core).
set -eu
dir=$(mktemp -d)
cp -r src/epona "$dir/"
read -r inc ext < <("$py" -c 'import sysconfig;print(sysconfig.get_path("include"),sysconfig.get_config_var("EXT_SUFFIX"))')
flags=(-fPIC -fsanitize=address,undefined -fno-omit-frame-pointer -O1 -I"$inc")
for src in native/vendor/simdjson/simdjson.cpp native/json_bridge.cpp; do
    g++ -std=c++17 -DSIMDJSON_EXCEPTIONS=0 "${flags[@]}" -c "$src" -o "$dir/$(basename "$src").o"
done
gcc -shared "${flags[@]}" native/eval_hook.c "$dir"/*.o -lstdc++ -ldl -o "$dir/epona/_epona_hook$ext"
testfile="$PWD/tests/test_fused_json.py"
cd "$dir"
export PYTHONMALLOC=malloc PYTHONPATH="$dir" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export LD_PRELOAD="$(gcc -print-file-name=libasan.so):$(g++ -print-file-name=libstdc++.so)"
export ASAN_OPTIONS=detect_leaks=0 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1
"$py" -m pytest -c /dev/null -s -v "$testfile"
