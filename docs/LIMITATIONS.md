# Documented Limitations & Unresolved Research Questions

We treat honest reporting of performance envelopes, regressions, and architectural boundaries as essential.

## Measured Regressions & Boundary Conditions

1. **Plain All-Rust Pydantic v2 Single-Item Validation (`0.91×`)**:
   - On plain `BaseModel` schemas with no pure-Python validators, Rust `pydantic_core` constructs CPython 3.12 managed-dict instances internally faster than `abi3` Limited API `tp_alloc` + `set_dict` + `PySet_New`.
   - *Mitigation*: `enable_pydantic_override` is `False` by default. Tier 2 shines on pure-Python `jsonschema` (**55.6×**), batch validation (`try_validate_batch`, **5.34×**), fused zero-allocation `filter_sum` (**48.95×**), dataclasses, binary protocols, and Pydantic models with pure-Python custom validators (as shown in `ape-zig-research`).
2. **Wrapping Already-C Stdlib Functions (`binascii.unhexlify`: `0.16×` when wrapped in Python)**:
   - Adding a Python `@functools.wraps` dispatch wrapper around a `0.18 µs` C function adds ~`1.0 µs` of pure overhead.
   - *Mitigation*: Tier 1 does not auto-wrap C stdlib single-call functions; SIMD hex acceleration is delivered via batch parallel kernels (`try_parallel_unhex_batch`, **1.92×**) and fused native compositions.
3. **NumPy-Switched Third-Party Packages (`utm.from_latlon`: `0.95×` when NumPy is installed)**:
   - When `numpy` is installed in the environment, `utm` dynamically switches `mathlib` from stdlib `math` to `numpy`, calling NumPy scalar ufuncs per coordinate (which Tier 3 cannot lift) while paying PEP 523 guard overhead on small helpers (`mod_angle`, `check_valid_zone_number`).
   - Similarly, on very short scalar functions (`noop_scalar`, `109.8 ns` stock), the PEP 523 native dispatch + argument unboxing boundary costs **+45.8 ns/call** (`155.6 ns`), so functions doing `< ~10` scalar operations should remain in CPython unless inlined into a caller loop.
4. **Startup Latency (`+148.7 ms` for `import zigaccel; zigaccel.install()`)**:
   - Loading Python's `dis`, `subprocess`, `hashlib`, and the Tier 3 compiler modules adds ~138–149 ms on cold interpreter startup (reduced from 247 ms after making Zig discovery, `jsonschema`, and `packaging` lazy). For short-lived CLI scripts (<150 ms total runtime), `zigaccel` will not break even unless the compiler modules are also imported lazily on first hot-trigger.
5. **GIL-Free Multi-Core Scaling in 2-vCPU Containers**:
   - Tier 3 compiled loops release the GIL (`PyEval_SaveThread` / `PyEval_RestoreThread`) and passed 4-thread concurrent stress testing (`test_multithreaded_gil_free_correctness`). On this 2-vCPU VM container, 2-thread wall time was `18.25 ms` vs `16.48 ms` single-thread (`0.90×`) due to container CPU scheduling contention rather than GIL serialization (consistent with `ape-zig-research`'s multi-core benchmarks showing 3.27×–3.90× scaling on dedicated 4–8 core hardware).

## Current Architectural Limitations

- **No On-Stack Replacement (OSR)**: A single long-running loop inside `<module>` or a function called only once is not entered natively until the next call (`loop_threshold=2`). Supporting OSR inside `_PyEval_EvalFrameDefault` requires deeper interpreter integration (e.g., CPython Tier 2 micro-ops / CinderX).
- **No Inter-Procedural Inlining Yet**: Tier 3 compiles one `PyCodeObject` at a time (plus self-recursion). When a hot outer function calls another pure Python helper (like `utm.from_latlon` calling `in_bounds`), the outer function is currently rejected until cross-function inlining is added.
- **No Arbitrary Heap Object / Dict / Custom Class Lowering in Tier 3**: Functions manipulating general Python `dict`s, `set`s, arbitrary-length strings, or custom class attributes stay in CPython (or use Tier 2 schemas where applicable).
- **CPython 3.12 Specific Eval-Frame Hook**: `_zigaccel_core.abi3.so` is portable across CPython 3.11+, while `_zigaccel_hook` relies on CPython 3.12's `_PyInterpreterFrame` layout (`internal/pycore_frame.h`). CPython 3.13/3.14 require a thin version-specific `#if PY_VERSION_HEX` adapter for `_PyInterpreterFrame` field names.
- **Cold Tier 3 Compilation Requires Zig**: Precompiled Tier 1/Tier 2 kernels and warm-cached Tier 3 `.so` artifacts require zero Zig toolchain at runtime, while cold Tier 3 JIT compilation invokes `zig build-lib` (~110–240 ms per function after initial Zig stdlib cache warm-up).

## Unresolved Research Questions

1. **Lazy Compiler Import & Cost-Model Gating**: Importing `tier3.lifter`/`codegen`/`compiler` lazily inside `_on_compile_trigger` could drop startup overhead from ~148 ms to <15 ms. Paired with a bytecode cost model (skipping tiny loop-free functions whose native dispatch overhead exceeds bytecode savings), this would eliminate regressions on tiny scalar helpers.
2. **Inter-Procedural Specialization & Guarded Inlining**: Inlining callee bytecode (guarded by callee code/global version watches) would unlock full-function acceleration of packages like `haversine` (raising `1.11×–1.70×` to >`10×` by eliminating the outer Python wrapper) and `utm`.
3. **Single-Pass List Streaming Without Intermediate Unboxing Buffer**: Currently `list[f64]`/`list[i64]` parameters are unboxed into a contiguous stack/heap buffer before the native loop (enabling GIL release and fast multi-pass loops). For single-pass loops (`fused_comp`), streaming directly over `PyListObject.ob_item` with guarded unboxing could cut `fused_comp` time by another 2×–3×.
4. **CPython 3.13+ Experimental JIT & Free-Threaded (`3.13t`) Interoperability**: Evaluating how `zigaccel`'s typed Zig backend composes with CPython 3.13's copy-and-patch JIT and PEP 703 free-threaded builds (where GIL-free native execution becomes even simpler).
5. **Pre-Shipping Tier 3 Artifact Bundles**: Investigating deterministic AOT profile-guided pre-warming (`zigaccel build-cache`) so production container images ship precompiled `.so` caches with zero Zig compiler installed in production.
