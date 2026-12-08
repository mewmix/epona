# Interpreter and platform portability — next agent campaign

Do not interrupt the current performance campaign or rewrite the engine. Work on a separate branch after syncing main. Commit, push and verify every independent validated checkpoint; retain evidence in the empirical ledger. CI runs automatically on main only; use local full tests and optional manual CI before integration.

## Current boundary

- Tier 1/2: native core declares Py_LIMITED_API 0x030B0000 (CPython 3.11), but actual minimum and stable ABI compliance must be tested; do not infer support from the .abi3.so filename.
- Tier 3: current build only emits the eval-frame hook for CPython 3.12. It directly uses private interpreter frames, datastack ownership, monitoring internals, code units, dict/type watchers, and unstable code-extra APIs. The bytecode lifter also assumes 3.12 opcode encodings and inline caches. Do not enable it on another minor version by changing a version predicate alone.
- Full published wheels initially target GIL-enabled CPython 3.12 on Linux x86-64/AArch64 and macOS x86-64/ARM64. Windows and free-threaded builds require distinct work.

## Pass A — establish version matrix

1. Build and run Tier 1/2 tests against ordinary GIL-enabled CPython 3.11, 3.12, 3.13, 3.14, 3.15. Audit native core imports/exports against Stable ABI (abi3audit where applicable), exact API signatures, buffer layouts, ownership, Pydantic/JSON Schema dependency compatibility and native hits. Never claim ABI compatibility merely because import succeeds.
2. Verify per-version wheel tags, clean installed-wheel imports, absence of Zig, CLI behavior, semantic parity, native hits and fallbacks. Core-only distributions must be clearly distinguished from full Tier 3 support. Avoid overlapping core-only abi3 and full wheels unless resolver selection and support metadata are proven.
3. Record actual platform/interpreter/build combinations and failures, including available compiler and dependency versions. Keep unsupported combinations excluded from release matrix. Do not publish silently degraded wheels.

## Pass B — version-specific Tier 3 adapters

Prioritize 3.13, then 3.14, then 3.15 (newly stable); assess 3.11 after measuring demand and remaining lifecycle. Maintain 3.12 as the regression reference. Share engine logic rather than duplicating the hook.

- Separate private CPython frame/stack ownership, locals and stack-reference access, code metadata, interpreter monitoring, watcher registration, dynamic loader and eval-hook installation into narrow version adapters. Review CPython upstream source for each target. Validate frame clearing/popping, tracing, profiling, exceptions, generator/coroutine rejection, recursion, pending calls, reentrant destructors, GIL release and third-party hook collisions. Use debug builds plus ASan/UBSan, targeted differential tests, and subprocess stress.
- Normalize bytecode into a version-independent internal instruction model. Audit CALL conventions, stack effects, jump units, inline caches, adaptive/specialized opcodes, EXTENDED_ARG, exception tables, comprehension lowering and combined/fused instructions. Generate opcode and cache metadata using the target interpreter; never hardcode assumptions from another minor. Fail closed on unsupported semantics.
- Preserve exact numeric and object semantics, dependency invalidation and per-interpreter ownership. Include interpreter ABI/version and adapter/lifter/native contract fingerprints in cache keys. Cross-version native cache reuse must be rejected.
- Measure each supported version against its own stock interpreter and previous baseline; report startup, native dispatch, unboxing, compilation, coverage and real application end-to-end results. New CPython optimization strategies may change profitability.

## Pass C — platform and packaging expansion

- Add CPython minors to the release wheel matrix only after the full native-hit, differential, installed-wheel, sanitizer and benchmark checks pass. Pin/qualify cibuildwheel and Zig versions that actually support the new interpreter.
- Investigate Windows x64 and ARM64: replace dlfcn with LoadLibraryEx/GetProcAddress/FreeLibrary, POSIX fcntl with a safe Windows lock backend, portable timing/compiler attributes, native .pyd linkage and Python DLL exports, target-aware Zig JIT output. Verify DLL search security, artifact lifecycle and concurrency. Do not ship placeholder Windows wheels.
- Evaluate musllinux after full native qualification.
- Keep free-threaded CPython and subinterpreters explicitly unsupported until per-interpreter runtime state, reference lifetimes, concurrent mutations and synchronization are audited and tested. PyPy and alternative interpreters require a separate backend; PEP 523 does not make them drop-in targets.

## Exit criteria

Update the release matrix, wheel smoke tests, README and compatibility docs only for combinations demonstrated to pass. Keep 3.12 performance and correctness. Record unsupported combinations and next work. Main alone publishes; no manual version bump per agent checkpoint.
