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

## Follow-up after the M1 run

The [first independent M1 report](../results/fused-json/mac-m1-20261212.md) established 135.56x warm distance acceleration and exposed a deployment-target mismatch. The build now propagates the same target to Zig, C and C++ and verifies the actual object and extension load commands against the candidate wheel tag. The next Mac run must confirm the fix. A narrow cold-admission change avoids importing fusion-only matchers for decode-only or nonmatching regions and avoids recomputing the original witness signature for both import layouts. The speed effect is not yet measured.

For the next qualification, run:

```bash
git pull --ff-only
EPONA_SCALE=1 EPONA_FULL_TESTS=1 bash benchmarks/competitive/fused_json/validate_mac.sh
```

The default main panel is unchanged. Optional scaling adds eight size/query combinations with three randomized blocks per combination (override EPONA_SCALE_BLOCKS). The full regression suite installs test-only dependencies after all timing measurements. Admission telemetry is collected outside the timed interval. Each scale retains separate raw rows and summaries; small or unsupported inputs may intentionally fall back. Check the archive's exit status, not just a benchmark table. If the Mach-O check fails or a regression is found, send the failure archive rather than bypassing the gate.

## Follow-up after the second M1 run

Commit 3292d72 passed Mach-O metadata checks and the full regression run (282 passed, three optional-dependency skips). See [second M1 report](../results/fused-json/mac-m1-20261212-followup.md). The earlier four-call warm mean includes invocation two, which can trigger generic compilation. The small total penalty appeared with SIMD disabled as well as in decode-only mode. A generation-local cold guard now prevents that unnecessary callback for recognized JSON reduction shapes while fusion is disabled; the same code is reconsidered on reinstall. This native change still needs Mac qualification.

```bash
git pull --ff-only
EPONA_DIAGNOSTICS=1 EPONA_FULL_TESTS=1 bash benchmarks/competitive/fused_json/validate_mac.sh
```

This keeps the seven-block primary panel and separately runs 16 calls after the first invocation for three blocks on 16-row and 4096-row fixtures. Diagnostics retain each call, median last-half time, rejection reasons, global hook counter deltas, per-code counters, and opt-in JSON cold phase timings (imports, guard, normalization, binding proof, field/polynomial recovery, compiler witness, descriptor, attach). The phase timings are diagnostic, not uninstrumented performance evidence. Additional Jinja2, MarkupSafe, Django, eth-utils, rlp and eth-abi dependencies are installed only for the full test suite. No changes to input limits, materializer, numeric contract, or profitability thresholds have been made yet.

## Third M1 run: c5feead

See [qualification evidence](../results/fused-json/mac-m1-20261212-diagnostics.md). The disabled-mode guard passed reinstall tests and all disabled diagnostic workers recorded zero compile triggers. The first real fused admission spends about 80–85% of its time importing Python modules. The next change defers the unrelated general aggregation planner import until lift_sum is actually invoked; do not count moving an import into installation as an end-to-end speedup. A separate CPython import-time trace is collected with EPONA_DIAGNOSTICS=1, outside the primary timing panel. The Ethereum reference test failed before installing Epona because eth-hash had no hashing backend. The full-test setup now installs eth-hash[pycryptodome]; rerun the full suite before claiming all tests passed.

## Fourth M1 run: 945329c

[Qualification evidence](../results/fused-json/mac-m1-20261212-qualified.md): 287 regression tests passed without skips, 17 focused tests passed, all Mach-O checks passed. The first-call median fell to 2.042 ms, admission to 1.692 ms, imports to 1.326 ms (separate runs, not paired between commits). The next import-graph experiment isolates the unchanged MomentIR class and lazily imports the type lattice only when prepared typed-VM execution needs it. Compatibility import from tier3.ir is retained. A fresh-process test asserts the general typed IR/type lattice and aggregation planner are absent when importing the JSON recognizer. This follow-up is not yet natively qualified; the preceding Mac result belongs to 945329c, not the new commit.

## Fifth M1 run: dfa6645

[Qualification evidence](../results/fused-json/mac-m1-20261212-fifth.md): 288/288 full tests, 18/18 focused tests, 436 workers and 277 projections. First distance call 1.748 ms and admission 1.404 ms. The follow-up refactor shares the existing node constants and arena builder between schema compilation and JSON projection, retains the old descriptor import aliases, and removes the general type-schema compiler from JSON recognition. The new layout and dependency tests must pass. With EPONA_DIAGNOSTICS=1 a separate materialization control measures the same native parser's validation-only and direct scanner paths at 4096 and 16384 records in seven paired fresh-process blocks. Both paths check native counters and decoded parity where applicable; the difference estimates graph construction plus scanner overhead, not an isolated allocation measurement. Destruction of the prior result is timed separately. Primary performance timings remain unchanged. This is the last planned small import-graph refactor; use materialization evidence and matched before/after experiments before additional performance changes.

## Sixth M1 run: 693de5d

[Qualification evidence](../results/fused-json/mac-m1-20261212-sixth.md): 289 full tests, 19 focused tests, all passed; 436 benchmark workers plus 28 direct materialization controls. The paired native control attributes approximately 445 µs at 4096 records to graph construction plus scanner overhead, separate from 173 µs parse/validation and 113 µs destruction. Cold admission is now 1.287 ms. The next experiment adds a private CPython 3.12-only known-hash scanner to compare with the normal scanner in the same wheel and randomized blocks. It is never installed by Epona; other Python versions retain the original API. A parity test covers nested key-cache collisions, duplicate keys, Unicode, document-local identity and scanner error fallback. EPONA_DIAGNOSTICS=1 runs the new comparator automatically on 3.12. No benefit is claimed until measured; if it is not materially beneficial, remove it rather than add a permanent private-API maintenance burden.
