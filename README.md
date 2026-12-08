# Epona

**Native speed. Unmodified Python.**

Epona is a transparent native acceleration runtime for CPython powered by Zig. Change your launch command, not your application.

```bash
uv run epona app.py
```

Epona automatically recognizes eligible hot computations, selects precompiled native kernels or compiles profitable specializations, and falls back to CPython where necessary. No decorators, type annotations, mandatory optimization flags, or replacement interpreter.

Built on [ape-zig-research](https://github.com/mewmix/ape-zig-research).

## Quickstart

### Install a prebuilt wheel (no Zig toolchain)

CI builds native wheels for ordinary GIL-enabled **CPython 3.11, 3.12, 3.13, 3.14, and 3.15** across:
- **Linux**: `manylinux_2_28` and `musllinux_1_2` (`x86_64`, `aarch64`)
- **macOS**: Intel (`x86_64`) and Apple Silicon (`arm64`)
- **Windows**: `AMD64` and `ARM64`

Every wheel target must pass compiler-free installed-wheel smoke tests before publishing. Free-threaded builds (`cp314t`/`cp315t`) and subinterpreters remain unsupported and are excluded from wheel publication.

Open [GitHub Releases](https://github.com/mewmix/epona/releases) and choose the newest validated main prerelease. Each release includes exact, platform-specific installation commands, so no local Zig or C compiler is required.

From your application project, use the matching wheel URL from the release notes (replacing `3.12` with any supported CPython 3.11–3.15 minor):

```bash
uv run --python 3.12 --with "<wheel URL>" epona app.py
```

For persistent installation in a compatible uv project:

```bash
uv add "<wheel URL>"
uv run epona app.py
```

Replace the placeholder with the actual release asset URL. Wheels contain the native runtime (Tier 1, Tier 2, Tier 3 PEP 523 hook, and zero-JIT structural kernels); Zig is optional for new Tier 3 JIT specializations (installable via `epona[jit]` / `ziglang==0.14.1`). After PyPI publishing is configured, development releases can also be installed with `uv add "epona==<release version>"` (explicit prerelease pin). No PyPI release is assumed yet.

### Build from source

Build from source with GIL-enabled CPython 3.11–3.15 and Zig 0.14.1 (Linux, macOS, or Windows with MSVC build tools):

```bash
git clone https://github.com/mewmix/epona.git
cd epona
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python ziglang==0.14.1
.venv/bin/python native/build_native.py
uv pip install --python .venv/bin/python -e .
```

Run an existing script or Python module in the environment where Epona and the application's dependencies are installed:

```bash
uv run epona app.py
uv run epona -m ape compile
```

Optional diagnostics:

```bash
uv run epona run --stats app.py
uv run epona profile app.py
uv run epona analyze app.py
uv run epona verify app.py
```

The `verify` command executes the workload twice (stock CPython and Epona); use it only with workloads safe to repeat. It compares stdout and exit status, not all observable behavior.

Direct script and module execution are already implemented. Inline code (`-c`) and transparent installed console-entry-point execution are planned frontend improvements, not current capabilities. No PyPI release is assumed by these instructions.

## Architecture

| Tier | Execution strategy |
| --- | --- |
| 1 — Native kernels | Package/version-guarded substitution, SIMD kernels, buffer operations and native composition. |
| 2 — Runtime schemas | Native descriptor arenas, JSON Schema and Pydantic adapters, binary layouts, lazy records and fused aggregation. |
| 3 — Automatic specialization | CPython 3.11–3.15 PEP 523 eval-frame hook (`py_frame_adapter.h`), version-aware bytecode frontend, typed IR/CFG, structural precompiled-kernel matching, guarded Zig compilation and version-isolated persistent native artifact caching. |

Tier 3 combines compact cold metadata, representation-aware polymorphic inline caches, per-namespace dependency epochs, bounded leaf inlining, sequence streaming and profitability-based compilation admission. Exact-type guards, checked arithmetic, dependency validation, and conservative fallback preserve CPython as semantic authority.

### Programmatic Activation

```python
import epona

epona.install()   # Idempotent; also works as a context manager: `with epona.install():`
# ... unmodified application / third-party package code runs here ...
print(epona.stats())
epona.uninstall()
```

## Empirical performance

These are recorded checkpoint measurements on Linux x86_64, CPython 3.12.16 and Zig 0.14.1, not universal application speedups or a single full-suite run at the branch tip. See the [optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md) for configurations, raw measurements, limitations and correctness evidence.

### Zero-JIT native execution (Pass 6)

Structural IR matching recognizes integer builtin sums, typed sum loops, zip dot products, filtered integer reductions, enumerate early-exit searches, and byte counting. Eligible kernels execute with new Zig JIT compilation disabled:

```python
with epona.install(enable_zig_jit=False):
    # Existing application code; native extensions must already be built.
    ...
```

| Workload | Stock CPython | epona | Speedup |
| --- | ---: | ---: | ---: |
| Byte count, 51.2 KB | 1.068 ms | ~1.4 µs | **771.7×** |
| Search first element, 100k list | 129.54 ns | 120.22 ns | 1.08× |
| Search middle | 999.34 µs | 280.58 µs | 3.56× |
| Search last | 1,962.91 µs | 610.92 µs | 3.21× |
| Search absent | 2,018.70 µs | 561.17 µs | 3.60× |
| Full-scan integer sum, 100k | 4,807.86 µs | 1,148.99 µs | 4.18× |

The full-scan JIT sum achieved 6.32× but cost approximately 210 ms to compile. The portable precompiled path avoids compilation but pays per-element Python C API conversion. Four-element callable vs capsule dispatch was effectively unchanged (323.6 vs 323.5 ns). Reported byte-count speedup uses unrounded timings.

### Runtime improvements

| Metric | Before | After | Checkpoint |
| --- | ---: | ---: | --- |
| All-tier import + install | 65.759 ms | 11.235 ms | Pass 5, fresh subprocesses; 5.85× |
| Native cold metadata heap, 500 code objects | 288,000 B | 16,736 B | Pass 2; 94.2% reduction |
| Static instructions in eval-frame symbol | 890 | 114 | Pass 2; not dynamic instruction count |
| Alternating int/float lists | 78.76 ms | 16.90 ms | Pass 3; 4.66× |
| Inlined dependency dispatch | 310.3 ns | 293.1 ns | Pass 4 |
| Tiny helpers, ungated vs gated JIT | 9,258.3 ms | 6.45 ms | Pass 5; stock was 0.072 ms |
| Warm artifact attachment | 3.101 ms | 0.082 ms | Earlier manifest checkpoint; 37.83× |

The earlier warm attachment benchmark reused runtimes within a process. Installed PEP 523 hooks may inhibit CPython's inline Python-to-Python calls even for unsupported code. Profitability gating reduces compilation waste, not all hook overhead.

### Full-suite campaign baseline (Pass 0, before Passes 1–6)

Randomized seven-round medians; see the ledger for native hit counts and fallback details.

| Workload | Stock (ms) | epona (ms) | Speedup |
| --- | ---: | ---: | ---: |
| Bytes FNV-1a, 51 KB | 10.891 | 0.079 | 137.54× |
| Leibniz pi, 200k | 27.458 | 0.430 | 63.86× |
| ASCII digit sum, 38 KB | 4.711 | 0.077 | 61.50× |
| Spectral step, 250 | 19.314 | 0.509 | 37.95× |
| jsonschema validation, 1k | 87.766 | 2.463 | 35.64× |
| Prime sieve, 100k | 13.102 | 0.574 | 22.82× |
| Recursive Fibonacci, 30 | 208.891 | 14.623 | 14.29× |
| Integer comprehension, 50k | 2.106 | 0.457 | 4.61× |
| Zip dot, 50k | 2.885 | 0.739 | 3.90× |
| colorsys RGB to HSV, 50k | 75.107 | 27.065 | 2.78× |
| haversine, 20k | 27.261 | 25.274 | 1.08× |
| utm with NumPy, 5k | 237.163 | 253.988 | **0.93×** |

The ledger reports 12.30× geometric mean across these twelve transparent workloads, 57.53% time-weighted native coverage and 99.99% call-count coverage. These figures describe this benchmark set, not arbitrary Python programs. A rejected float builtin-sum benchmark had no native hits and is excluded from the acceleration table.

Equivalent explicit Tier 1/2 API comparisons: binary fused aggregation 5.10×, binary dictionary decoding 1.44×, batch unhex 1.31×, record filter/sum 1.21×, Pydantic batch dictionary validation 1.11×, Pydantic model construction 0.95×. The single-item Pydantic override remains opt-in. These replace historical inequivalent comparisons.

## Correctness and compatibility

The campaign adds exact mixed int/float comparisons, buffer and GIL lifetime safeguards, descriptor validation, stale-compilation revalidation, frame ownership and C-stack headroom safeguards, runtime generations, representation-aware PICs, per-namespace dependency invalidation and bounded compilation profitability. The ledger records ASan/UBSan checks (0 errors) and 76 passing pytest tests across CPython 3.11–3.15 on Linux (glibc and musl) and Windows; these are recorded empirical results, not formal verification.

Full Tier 1, Tier 2, and Tier 3 support covers ordinary GIL-enabled **CPython 3.11, 3.12, 3.13, 3.14, and 3.15** on Linux (`manylinux_2_28` & `musllinux_1_2`, x86_64/aarch64), macOS (`x86_64`/`arm64`), and Windows (`AMD64`/`ARM64`). Free-threaded builds (`Py_GIL_DISABLED`, `cp314t`/`cp315t`) and subinterpreters remain explicitly unsupported until separately qualified. Unsupported or unprofitable code falls back to CPython; cold compilation may outweigh short-lived workload gains.

## Documentation & verification

- [Optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md) and [empirical measurements](benchmarks/empirical/)
- [Architecture](docs/ARCHITECTURE.md), [compatibility](docs/COMPATIBILITY.md), [limitations](docs/LIMITATIONS.md): consult the ledger for newer implementation changes.

After building the native extensions:

```bash
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m pytest -v
.venv/bin/python -m ziglang test native/core_simd.zig
.venv/bin/python benchmarks/run_benchmarks.py
.venv/bin/python benchmarks/empirical_harness.py
.venv/bin/python benchmarks/startup.py
.venv/bin/python benchmarks/sequence.py
.venv/bin/python benchmarks/regions.py
.venv/bin/python benchmarks/warm_load.py
```

## CI and publishing

Only pushes to `main` automatically run the release workflow. Feature branches and agent checkpoint commits do not trigger automatic CI; a manual workflow dispatch can validate a branch without publishing. Main builds must pass native tests, same-runner interleaved regression checks, Windows native+JIT verification, and all 40 wheel smoke tests before releasing.

Each validated main build receives a unique PEP 440 development version (`0.1.0.devN`, where N is the workflow run number) embedded in wheel metadata and a matching GitHub prerelease tag (`v0.1.0.devN`). Reruns use the same version. The source base version is maintained in `pyproject.toml`; CI stamps only its disposable checkout and does not make recursive version-bump commits. Release notes include direct install commands for all built wheel targets.

For optional PyPI publishing, configure the trusted publisher for owner `mewmix`, repository `epona`, workflow `wheels.yml`, environment `pypi`, restrict the environment to `main`, and set repository variable `PUBLISH_PYPI=true` only after confirming the package name is available. CI supplies unique versions automatically; published versions cannot be overwritten. CI artifacts are not public package releases.

Hosted-runner regression checks compare stock-normalized runtime across 3 interleaved baseline/candidate pairs against the previous released main ancestor (falling back to the previous main commit before the first release) on the same runner, with explicit tolerances for noise; correctness and native-hit assertions remain mandatory. Review uploaded baseline/candidate JSON for failures. The historical ledger is not overwritten.

## Interpreter portability

Full Tier 1, Tier 2, and Tier 3 support spans ordinary GIL-enabled **CPython 3.11–3.15** across Linux (`manylinux_2_28` & `musllinux_1_2`), macOS, and Windows (`AMD64` & `ARM64`). `_epona_core` is audited against `Py_LIMITED_API 0x030B0000` (`abi3audit`: 0 violations), `_epona_hook` isolates interpreter-version internals behind `native/py_frame_adapter.h`, and Tier 3 lowers bytecode via the target interpreter's own `dis` metadata in `src/epona/tier3/bytecode_frontend.py`. See [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) and [docs/PORTABILITY_PLAN.md](docs/PORTABILITY_PLAN.md) for the complete compatibility matrix, 5-version benchmark results, and remaining research targets (free-threaded CPython and subinterpreters).

## Development status

Experimental native runtime under active optimization. Passes 0–6 and the CPython 3.11–3.15 / multi-platform portability campaign are recorded in the [optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md). Regenerate full-suite results after subsequent checkpoints before making release-wide performance claims.
