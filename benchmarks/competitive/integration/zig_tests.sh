#!/usr/bin/env bash
# Run on Linux with the shared CPython development library and a built core.
set -euo pipefail
inc=$(python -c 'import sysconfig; print(sysconfig.get_path("include"))')
lib=$(python -c 'import sys; print(sys.base_prefix + "/lib")')
ver=$(python -c 'import sys; print("%d.%d" % sys.version_info[:2])')
tmp=$(mktemp -d)
ln -s "$PWD/build/native/_epona_core.abi3.so" "$tmp/libepona_test.so"
export LD_LIBRARY_PATH="$tmp:$lib:${LD_LIBRARY_PATH:-}"
for file in $(grep -l '^test "' native/*.zig); do
    echo "$file"
    flags=()
    case "$file" in
        native/frontier_kernels.zig|native/math_wide.zig)
            flags=(-L"$tmp" -lepona_test -L"$lib" -lpython"$ver") ;;
    esac
    python -m ziglang test -O ReleaseSafe -lc -I"$inc" "$file" "${flags[@]}"
done
