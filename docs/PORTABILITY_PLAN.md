# Interpreter and platform portability — completed campaign

Status: completed for ordinary GIL-enabled CPython 3.11–3.15 and the 40-wheel platform matrix. The sections below preserve the original research plan as historical context. For current support, use [COMPATIBILITY.md](COMPATIBILITY.md); for empirical evidence, use the [optimization ledger](../benchmarks/empirical/OPTIMIZATION_LEDGER.md).

## Historical starting boundary (before campaign)

- Tier 1/2: native core declares Py_LIMITED_API 0x030B0000 (CPython 3.11), but actual minimum and stable ABI compliance must be tested; do not infer support from the .abi3.so filename.
- Tier 3: current build only emits the eval-frame hook for CPython 3.12. It directly uses private interpreter frames, datastack ownership, monitoring internals, code units, dict/type watchers, and unstable code-extra APIs. The bytecode lifter also assumes 3.12 opcode encodings and inline caches. Do not enable it on another minor version by changing a version predicate alone.
- Full published wheels initially target GIL-enabled CPython 3.12 on Linux x86-64/AArch64 and macOS x86-64/ARM64. Windows and free-threaded builds require distinct work.

## Pass A — original plan: establish version matrix

1. Build and run Tier 1/2 tests against ordinary GIL-enabled CPython 3.11, 3.12, 3.13, 3.14, 3.15. Audit native core imports/exports against Stable ABI (abi3audit where applicable), exact API signatures, buffer layouts, ownership, Pydantic/JSON Schema dependency compatibility and native hits. Never claim ABI compatibility merely because import succeeds.
2. Verify per-version wheel tags, clean installed-wheel imports, absence of Zig, CLI behavior, semantic parity, native hits and fallbacks. Core-only distributions must be clearly distinguished from full Tier 3 support. Avoid overlapping core-only abi3 and full wheels unless resolver selection and support metadata are proven.
3. Record actual platform/interpreter/build combinations and failures, including available compiler and dependency versions. Keep unsupported combinations excluded from release matrix. Do not publish silently degraded wheels.

## Pass B — original plan: version-specific Tier 3 adapters

Prioritize 3.13, then 3.14, then 3.15; assess 3.11 after measuring demand and remaining lifecycle. Maintain 3.12 as the regression reference. Share engine logic rather than duplicating the hook.

- Separate private CPython frame/stack ownership, locals and stack-reference access, code metadata, interpreter monitoring, watcher registration, dynamic loader and eval-hook installation into narrow version adapters. Review CPython upstream source for each target. Validate frame clearing/popping, tracing, profiling, exceptions, generator/coroutine rejection, recursion, pending calls, reentrant destructors, GIL release and third-party hook collisions. Use debug builds plus ASan/UBSan, targeted differential tests, and subprocess stress.
- Normalize bytecode into a version-independent internal instruction model. Audit CALL conventions, stack effects, jump units, inline caches, adaptive/specialized opcodes, EXTENDED_ARG, exception tables, comprehension lowering and combined/fused instructions. Generate opcode and cache metadata using the target interpreter; never hardcode assumptions from another minor. Fail closed on unsupported semantics.
- Preserve exact numeric and object semantics, dependency invalidation and per-interpreter ownership. Include interpreter ABI/version and adapter/lifter/native contract fingerprints in cache keys. Cross-version native cache reuse must be rejected.
- Measure each supported version against its own stock interpreter and previous baseline; report startup, native dispatch, unboxing, compilation, coverage and real application end-to-end results. New CPython optimization strategies may change profitability.

## Pass C — original plan: platform and packaging expansion

- Add CPython minors to the release wheel matrix only after the full native-hit, differential, installed-wheel, sanitizer and benchmark checks pass. Pin/qualify cibuildwheel and Zig versions that actually support the new interpreter.
- Investigate Windows x64 and ARM64: replace dlfcn with LoadLibraryEx/GetProcAddress/FreeLibrary, POSIX fcntl with a safe Windows lock backend, portable timing/compiler attributes, native .pyd linkage and Python DLL exports, target-aware Zig JIT output. Verify DLL search security, artifact lifecycle and concurrency. Do not ship placeholder Windows wheels.
- Evaluate musllinux after full native qualification.
- Keep free-threaded CPython and subinterpreters explicitly unsupported until per-interpreter runtime state, reference lifetimes, concurrent mutations and synchronization are audited and tested. PyPy and alternative interpreters require a separate backend; PEP 523 does not make them drop-in targets.

## Completed milestones and empirical status

All Pass A, Pass B, and Pass C milestones for ordinary GIL-enabled CPython 3.11–3.15 across Linux (`manylinux_2_28` & `musllinux_1_2`, `x86_64` & `aarch64`), macOS (`x86_64` & `arm64`), and Windows (`AMD64` & `ARM64`) are implemented and empirically qualified:

- **Pass A (Stable ABI core)**: `_epona_core` audited with `abi3audit` against `Py_LIMITED_API 0x030B0000` (0 violations); `PyExc_*` routed through C shims in `native/module_core.c` for clean Windows `dllimport` linking. Verified independently of `_epona_hook` across CPython 3.11–3.15.
- **Pass B (CPython 3.11–3.15 Tier 3 adapters & version-aware bytecode frontend)**:
  - `native/py_frame_adapter.h` isolates frame layout (`f_code`/`f_executable`/`_PyStackRef`), `stacktop`/`stackpointer`, frame ownership/teardown, monitoring/tracing, recursion/C-stack headroom (`epona_c_stack_has_headroom` + fallback frame unwinding via `g_fallback_marker`), watchers (`PyDict_Watch` on 3.12+, `ma_version_tag` on 3.11), and code-extra APIs.
  - `src/epona/tier3/bytecode_frontend.py` generates opcode, inline-cache, and stack-effect metadata from the target interpreter's `dis` module and normalizes 3.11–3.15 bytecode variations (`LOAD_COMMON_CONSTANT`, `LOAD_SMALL_INT`, `LOAD_FAST_BORROW*`, `TO_BOOL`, `POP_ITER`, 2-slot 3.15 `GET_ITER`, 3.11 `LOAD_METHOD` / `FOR_ITER`) into the shared IR.
  - `manifest-3` cache keys include `BYTECODE_FRONTEND_FINGERPRINT`, `cache_tag`, `SOABI`, and exact interpreter version to prevent cross-version artifact reuse.
  - Verified: 76/76 pytest tests on CPython 3.11.18, 3.12.16, 3.13.18, 3.14.10, 3.15.2 (Linux), 76/76 on `musllinux_1_2_x86_64`, 76/76 on Windows 3.12 and Windows 3.14 (including Tier 3 Zig JIT), ASan/UBSan 27/27 on 3.11/3.13/3.14/3.15, and 5-version stock-vs-Epona benchmarks (`9.01×`–`10.95×` transparent geomean).
- **Pass C (Platform expansion & release matrix)**:
  - POSIX dependencies abstracted in `native/platform_compat.h` (`LoadLibraryExA`/`GetProcAddress`/`FreeLibrary`, `QueryPerformanceCounter`, MSVC attributes) and `src/epona/tier3/compiler.py` (`msvcrt.locking` / `fcntl.flock`).
  - Windows Tier 3 Zig JIT generates libc-free `.dll` artifacts (`-target <arch>-windows-gnu`, `std.heap.page_allocator`, runtime `GetModuleHandleA("python3XX.dll")` + `GetProcAddress`, 6.4 s cold / 0.27 s warm, 7.6 KB DLL) requiring no Visual Studio or import libraries at runtime.
  - Full 40-wheel release matrix (`cp311`–`cp315` × `manylinux_2_28` x86_64/aarch64, `musllinux_1_2` x86_64/aarch64, `macosx` x86_64/arm64, `win_amd64`, `win_arm64`) qualified via CI run `48162441691` (10/10 jobs green, compiler-free installed-wheel smoke tests passing on all 40 wheels, 3-pair interleaved empirical regression gate green).
- **Remaining future research targets (explicitly excluded today)**:
  - Free-threaded CPython (`Py_GIL_DISABLED`, `cp314t`/`cp315t`) — requires separate per-interpreter synchronization, reference ownership, and concurrent mutation qualification.
  - Subinterpreters (`PyInterpreterState` isolation for module-global hook/watcher state).

Final release checkpoint: [v0.1.0.dev15](https://github.com/mewmix/epona/releases/tag/v0.1.0.dev15), validated at `420bf9d5` by [release CI run 48164512537](https://github.com/mewmix/epona/actions/runs/48164512537). Eleven jobs succeeded; optional PyPI publishing was skipped.
