#!/usr/bin/env bash
# Linux GCC. Run from the repository root after python native/build_native.py.
set -euo pipefail
dest=$(mktemp -d)
cp -r src/epona "$dest/"
inc=$(python -c 'import sysconfig;print(sysconfig.get_path("include"))')
suffix=$(python -c 'import sysconfig;print(sysconfig.get_config_var("EXT_SUFFIX"))')
flags=(-I"$inc" -g -O1 -fPIC -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
gcc "${flags[@]}" -shared native/module_core.c build/native/epona_core.o -o "$dest/epona/_epona_core.abi3.so"
g++ "${flags[@]}" -std=c++17 -DSIMDJSON_EXCEPTIONS=0 -c native/json_bridge.cpp -o "$dest/json_bridge.o"
gcc "${flags[@]}" -shared native/eval_hook.c "$dest/json_bridge.o" build/native/simdjson.o \
    -lstdc++ -ldl -lm -o "$dest/epona/_epona_hook$suffix"
export PYTHONPATH="$dest" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONMALLOC=malloc
export LD_PRELOAD="$(gcc -print-file-name=libasan.so)"
export ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
python -c 'import epona,sys;assert epona.HOOK_AVAILABLE and epona.CORE_AVAILABLE;print(epona.hook.__file__,sys.version)'
python -m pytest -ra --tb=short tests/test_{object_vm,object_qualification,phase3_pipelines,record_loop,dataclass_fast,networkx_link_pred,eval_hook,guarded_lookup,p0_safety,semantic_frontier,integration_qualification}.py
