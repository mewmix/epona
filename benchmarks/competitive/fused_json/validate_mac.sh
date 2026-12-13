#!/usr/bin/env bash
# Build and validate separate released and research wheels, without touching the user's venv.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"
[[ "$(uname -s)" == Darwin ]] || { echo "This bootstrap requires macOS; use validate_local.py directly elsewhere." >&2; exit 1; }
command -v uv >/dev/null || { echo "Install uv first (brew install uv)." >&2; exit 1; }
xcode-select -p >/dev/null || { echo "Run xcode-select --install first." >&2; exit 1; }
git diff --quiet && git diff --cached --quiet || { echo "Use a clean tracked checkout." >&2; exit 1; }
OUT="${1:-$HOME/epona-validation-$(date +%Y%m%d-%H%M%S)}"
mkdir "$OUT"
OUT="$(cd "$OUT" && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/epona-mac-XXXXXX")"
finish() {
    rc=$?
    trap - EXIT
    printf '%s\n' "$rc" > "$OUT/exit-status.txt"
    tar -czf "$OUT.tar.gz" -C "$OUT" . || { echo "Archive creation failed; results at $OUT"; exit 1; }
    echo "Send back: $OUT.tar.gz"
    if [[ "$rc" == 0 ]]; then rm -rf "$WORK"; else echo "Build/debug environment retained: $WORK"; fi
    exit "$rc"
}
trap finish EXIT
unset PYTHONPATH
export PYTHONNOUSERSITE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 EPONA_SIMD_JSON=
{
    git rev-parse HEAD
    git status --porcelain
    sw_vers
    uname -m
    sysctl -n machdep.cpu.brand_string || true
    sysctl -n hw.memsize || true
    xcrun clang --version
    uv --version
} > "$OUT/build-environment.txt" 2>&1
case "$(uname -m)" in
    arm64)
        ASSET=epona-0.1.0.dev29-cp312-cp312-macosx_11_0_arm64.whl
        SHA=99719c776c25a650d09fb5654291ee6df8ba5b55e64647be0f9e784ac5b931f7
        ;;
    x86_64)
        ASSET=epona-0.1.0.dev29-cp312-cp312-macosx_10_13_x86_64.whl
        SHA=7e584d437834c129005ca29ef38e2eb9ccd29caf8e583190e5ccd89d3578437f
        ;;
    *) echo "Unsupported Mac architecture" >&2; exit 1 ;;
esac
uv venv --python 3.12 "$WORK/candidate" 2>&1 | tee "$OUT/setup.log"
CAND="$WORK/candidate/bin/python"
"$CAND" -c 'import platform,sys; print(sys.version,platform.machine()); assert platform.machine() == sys.argv[1] and sys.version_info[:2] == (3,12)' "$(uname -m)" | tee -a "$OUT/build-environment.txt"
uv venv --python "$CAND" "$WORK/release" 2>&1 | tee -a "$OUT/setup.log"
REL="$WORK/release/bin/python"
mkdir "$WORK/wheels"
uv build --wheel --python "$CAND" --out-dir "$WORK/wheels" "$ROOT" 2>&1 | tee "$OUT/build.log"
wheels=("$WORK"/wheels/*.whl)
[[ "${#wheels[@]}" == 1 && -f "${wheels[0]}" ]] || { echo "Expected exactly one research wheel" >&2; exit 1; }
shasum -a 256 "${wheels[0]}" > "$OUT/wheel-sha256.txt"
uv pip install --python "$CAND" "${wheels[0]}" pytest 2>&1 | tee -a "$OUT/setup.log"
curl --fail --location --retry 2 "https://github.com/mewmix/epona/releases/download/v0.1.0.dev29/$ASSET" -o "$WORK/$ASSET" 2>&1 | tee -a "$OUT/setup.log"
(cd "$WORK"; printf '%s  %s\n' "$SHA" "$ASSET" | shasum -a 256 -c -) | tee -a "$OUT/wheel-sha256.txt"
uv pip install --python "$REL" "$WORK/$ASSET" 2>&1 | tee -a "$OUT/setup.log"
for dep in orjson==3.13.0 fastsimdjson==2.2.0; do
    if ! uv pip install --python "$CAND" "$dep" 2>&1 | tee -a "$OUT/setup.log"; then
        echo "Optional comparator unavailable: $dep" | tee -a "$OUT/setup.log"
    fi
done
uv pip freeze --python "$CAND" > "$OUT/candidate-packages.txt"
uv pip freeze --python "$REL" > "$OUT/release-packages.txt"
"$CAND" -c 'import epona; assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE and hasattr(epona.hook,"_json_stats"); print(epona.__file__)' | tee "$OUT/native-smoke.log"
"$REL" -c 'import epona; assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE; print(epona.__file__)' | tee -a "$OUT/native-smoke.log"
CORE="$("$CAND" -c 'import epona; print(epona.core.__file__)')"
HOOK="$("$CAND" -c 'import epona; print(epona.hook.__file__)')"
"$CAND" benchmarks/competitive/fused_json/check_macos_target.py "${wheels[0]}" \
    "$ROOT/build/native/simdjson.o" "$ROOT/build/native/json_bridge.o" "$CORE" "$HOOK" 2>&1 | tee "$OUT/macho-target.log"
"$CAND" -m pytest -o addopts='' -q tests/test_fused_json.py tests/test_macos_build_target.py tests/test_macos_target_check.py 2>&1 | tee "$OUT/fused-tests.log"
"$CAND" benchmarks/competitive/fused_json/validate_local.py --release-python "$REL" --output "$OUT" --blocks "${EPONA_BLOCKS:-7}" --calls "${EPONA_CALLS:-4}" 2>&1 | tee "$OUT/benchmark.log"

# Optional scaling uses the exact installed wheels; capture each size separately.
if [[ "${EPONA_SCALE:-0}" == 1 ]]; then
    mkdir "$OUT/scaling"
    for pair in 16:1 32:8 128:8 512:32 4096:1 4096:8 4096:128 16384:128; do
        rows="${pair%:*}"; queries="${pair#*:}"
        "$CAND" benchmarks/competitive/fused_json/validate_local.py --release-python "$REL" \
            --cases decode total distances --modes stock candidate-off decode fused fast orjson manual-stock manual-fast manual-orjson \
            --rows "$rows" --queries "$queries" --blocks "${EPONA_SCALE_BLOCKS:-3}" --calls "${EPONA_CALLS:-4}" \
            --output "$OUT/scaling/$rows-$queries" 2>&1 | tee -a "$OUT/scaling.log"
    done
fi
# Instrument separately; do not contaminate the primary timing panel.
if [[ "${EPONA_DIAGNOSTICS:-0}" == 1 ]]; then
    mkdir "$OUT/diagnostics"
    for pair in 16:1 4096:128; do
        rows="${pair%:*}"; queries="${pair#*:}"
        "$CAND" benchmarks/competitive/fused_json/validate_local.py --release-python "$REL" \
            --cases decode total distances --modes stock candidate-off decode fused \
            --rows "$rows" --queries "$queries" --blocks "${EPONA_PROFILE_BLOCKS:-3}" --calls 16 \
            --diagnostic --output "$OUT/diagnostics/$rows-$queries" 2>&1 | tee -a "$OUT/diagnostics.log"
    done
fi
# Separate import trace, never included in the benchmark timings.
if [[ "${EPONA_DIAGNOSTICS:-0}" == 1 ]]; then
    EPONA_SIMD_JSON=1 "$CAND" -X importtime benchmarks/competitive/fused_json/validate_local.py \
        --worker distances fused --rows 4096 --queries 128 --calls 4 \
        > "$OUT/import-trace-worker.json" 2> "$OUT/import-trace.log"
    for rows in 4096 16384; do
        "$CAND" benchmarks/competitive/fused_json/materialization_control.py \
            --rows "$rows" --output "$OUT/materialization-$rows.json" 2>&1 | tee -a "$OUT/materialization.log"
    done
fi
# Keep benchmark environments compiler-free until measurements are finished.
if [[ "${EPONA_FULL_TESTS:-0}" == 1 ]]; then
    uv pip install --python "$CAND" ziglang==0.14.1 'hypothesis>=6.100' 'pydantic>=2.0' \
        'networkx>=3.0' 'toml>=0.10' 'jsonschema>=4.0' 'msgpack>=1.0' haversine utm numpy \
        jinja2 markupsafe 'django>=5.2,<6' eth-utils rlp eth-abi 'eth-hash[pycryptodome]' 2>&1 | tee "$OUT/regression-setup.log"
    uv pip freeze --python "$CAND" > "$OUT/regression-packages.txt"
    "$CAND" -m pytest -o addopts='' -q --tb=short -rs tests 2>&1 | tee "$OUT/regression.log"
fi
