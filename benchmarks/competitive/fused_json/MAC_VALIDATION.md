# Local Mac validation

This is a research validation, not a main release. It builds and installs the exact checked-out candidate as a wheel and installs the SHA-verified main release v0.1.0.dev29 in a separate temporary environment. Both use the same native-architecture CPython 3.12. The isolated build uses Zig 0.14.1 and Xcode command line tools; the benchmark environments do not require Zig. All Epona modes disable new Zig JIT and disk caching.

## Run

Install uv and Xcode command line tools if needed (`brew install uv` and `xcode-select --install`). In a fresh checkout:

```bash
git clone -b research/fused-json-frontier https://github.com/mewmix/epona.git epona-mac
cd epona-mac
bash benchmarks/competitive/fused_json/validate_mac.sh
```

For a shorter smoke run, set EPONA_BLOCKS=1. Use the default seven randomized paired blocks for comparison. Keep the machine on power, avoid concurrent heavy workloads, and run natively, not under Rosetta. The script uses a fresh output directory under your home directory; optionally pass a new directory as the first argument.

The script records the commit, architecture, compiler, wheel hashes, installed dependency versions, native import results, focused JSON tests, all raw samples, paired summaries and any failures. It produces a timestamped .tar.gz even when a build, test or measurement fails after setup. Upload that archive back for analysis; it does not include installed packages or wheel binaries. Logs may contain local paths; review before sharing.

## Modes and interpretation

- Stock CPython with no Epona installation; published release with Epona activated; candidate with SIMD JSON disabled; candidate decode-only (EPONA_SIMD_JSON=decode); and full fusion (EPONA_SIMD_JSON=1).
- Optional orjson and fastsimdjson controls are attempted individually; failed installation is recorded and those modes are omitted rather than substituted.
- The same 4096-row/128-query fixture and original regions.py functions as the Linux campaign, plus a tiny decode control. Manual distance moments use the stdlib parser and installed alternative parsers on the same machine, with full Python object materialization.
- First call, median warm paired speedup, total process time, CPU time, native projection/materialization counts and output digests are saved. Every default-size fused mathematical invocation must project without Python record materialization or the harness exits unsuccessfully. A timing result without the expected native hits is not qualification.
- CinderX and PyPy are not required for this local run. The separate algorithm_control.py can be used in a compatible interpreter environment, but do not compare unmatched hosts or interpreter versions as if they were paired.

This is a diagnostic workload and focused correctness run, not the full 40-wheel portability gate, upstream application qualification, or full LLM inference. No release CI, automatic commits, or source changes are performed by the bootstrap. The portable harness was smoke-tested on Linux with stock/orjson (16 workers, no failures) and a dev29 distance worker; the Mac bootstrap and fused research wheel have not yet been executed on macOS.

For custom environments, run validate_local.py using the installed candidate interpreter and pass --release-python /path/to/release/bin/python. The --stock-only option exercises the harness without Epona. All numeric options must be positive. Defaults are seven blocks, 4096 records, 128 queries, four timed calls after the first invocation.
