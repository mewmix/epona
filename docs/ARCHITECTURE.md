# Architecture Deep Dive

`zigaccel` implements a three-tier hybrid native acceleration architecture for CPython backed by two native extension modules:

1. **`_zigaccel_core.abi3.so`** (CPython 3.11+ Limited API, `Py_LIMITED_API = 0x030B0000`): Portable Zig + C runtime requiring **zero Zig compiler on end-user machines**. Contains SIMD primitives, Tier 1 kernels, the Tier 2 recursive schema & binary descriptor engine, provenance-carrying `VerifiedStr`, `LazyRecord`, zero-copy `Py_buffer` interoperability, and a bounded `std.Thread.Pool` with clean unload teardown.
2. **`_zigaccel_hook` (`native/eval_hook.c`)** (Optional CPython 3.12 extension): Installs a lightweight PEP 523 frame evaluation hook (`_PyInterpreterState_SetEvalFrameFunc`), attaches per-code metadata via `PyUnstable_Code_GetExtra`, registers fine-grained `PyDict_Watch` / `PyType_Watch` / closure-cell guards, and dispatches hot functions directly to native Zig C-ABI entrypoints via a 4-entry Polymorphic Inline Cache (PIC).

```mermaid
flowchart TD
    App["Unmodified Python Application / 3rd-Party Package"] --> Hook["PEP 523 Eval-Frame Hook (_zigaccel_hook)"]
    App --> T1["Tier 1: KernelRegistry + Import Hooks"]
    App --> T2["Tier 2: Schema / JSON Schema / BinaryLayout"]

    Hook -->|"Cold / Blacklisted"| CPython["Stock CPython _PyEval_EvalFrameDefault"]
    Hook -->|"Hot Call + Guards Pass (PIC)"| Native["Native Zig Machine Code (dlopen .so) or Precompiled Kernel"]
    Native -->|"Deopt Before Side Effects (GUARD_FALLBACK)"| CPython

    Hook -->|"Compile Trigger"| Lifter["Bytecode -> Typed CFG/SSA IR Lifter"]
    Lifter --> Opt["Optimizer: Comprehension Fusion, Const-Fold, DCE, GIL Analysis"]
    Opt --> KM{"Matches Precompiled Kernel?"}
    KM -->|"Yes (<0.1 ms)"| Core["_zigaccel_core.abi3.so"]
    KM -->|"No"| Codegen["Header-Free Zig 0.14 Codegen + Content-Addressed Disk Cache"]
    Codegen --> Native

    T1 --> Core
    T2 --> Core
```

## Lessons Extracted & Generalized from `ape-zig-research`

1. **Runtime Descriptors Match Comptime AOT Within 1–2%**: `ape-zig-research` proved that a flat `FieldDesc[]` loop retains 96–99% of monomorphized Zig `comptime` speed with zero per-schema compile latency. `zigaccel` generalizes this to an arbitrary recursive `SchemaNode[]` flat arena (`native/schema_engine.zig`) covering Python types, dataclasses, TypedDicts, Pydantic v2 models, JSON Schema Draft 7/2019-09/2020-12, and variable-length binary protocols (`BinarySchema`).
2. **Unique `GUARD_FALLBACK` Sentinel**: Unlike Ethereum ABI decoders (which never return `None`), generalized Python functions and `Optional[T]` schemas legitimately return `None`. `_zigaccel_core` allocates a unique singleton object `GUARD_FALLBACK` so zero-exception guard failures never collide with `None`.
3. **Provenance Tracking (`VerifiedStr`)**: Generalized from `VerifiedAddress` to a lightweight `str` subtype checked via O(1) `Py_IS_TYPE` pointer comparison, eliminating redundant ASCII/format re-validation across nested boundaries.
4. **Deferred Materialization (`LazyRecord`)**: Generalized from `LazyTransfer` to any `BinaryLayout`. `za_bin_scan_lazy` validates frame framing and records byte offsets in a single Zig pass; field `PyObject*`s are constructed on demand only for accessed fields.
5. **Direct Slot-Level Construction & Empirical Evidence Against Regressing Rust `pydantic_core`**: `ape-zig-research` beat `pydantic_core` by 14.7× on `Receipt` because `Receipt` called a pure-Python Keccak address validator (`11.7 µs × 3`). Benchmarking `zigaccel`'s `abi3` single-item Pydantic slot constructor against plain all-Rust `pydantic_core` revealed that CPython 3.12's managed-dict replacement (`set_dict`) + `PySet_New` made single-item plain `BaseModel.model_validate` slightly slower (`0.91×`). Accordingly:
   - `enable_pydantic_override` defaults to `False` (zero regression on plain Rust `pydantic_core` models).
   - Pure-Python `jsonschema` validation (which has no Rust engine) runs through the exact same `Schema` arena using zero-copy `try_check()` for a **55.6× speedup**.
   - Batch dict validation (`try_validate_batch`) achieves **5.34×** over `pydantic_core`, and fused zero-allocation `filter_sum` achieves **48.95×**.
6. **No Python-Wrapper Regressions on C Stdlib Calls**: Wrapping CPython's C `binascii.unhexlify` in a Python dispatch shim regressed single-call latency to `0.16×` due to Python wrapper overhead (`~1 µs` on a `0.18 µs` C call). We removed auto-wrapping of C `binascii` and use SIMD hex via zero-overhead batch/parallel (`1.92×`) and fused compositions (`unhex + byte_freq`).

## PEP 523 Frame Ownership & Guard Architecture (`native/eval_hook.c`)

- **Zero Private Symbols & Chunk-Boundary Safety**: When `za_eval_frame` executes a specialized function natively, it checks `frame->owner == FRAME_OWNED_BY_THREAD` and `(PyObject **)frame > &tstate->datastack_chunk->data[0]` so popping never touches `_PyStackChunk` allocation/freeing. Locals, `f_funcobj`, `f_locals`, and `f_code` are decref'd cleanly and `tstate->datastack_top` is restored to `(PyObject **)frame`, verified refcount-neutral across 20,000+ calls (`tests/test_eval_hook.py`).
- **Fine-Grained Event-Driven Invalidation**:
  - `PyDict_Watch` on module `f_globals` filters against a watched set of **actually referenced global key names** so mutations to unrelated module globals (e.g., module-level loop variables) trigger zero spurious invalidations.
  - `PyDict_Watch` on `f_builtins` detects any builtin shadowing in O(1).
  - `PyType_Watch` detects class/method monkey-patching in O(1).
  - Closure-cell guards snapshot `PyCell_GET(cell)` pointers for captured read-only freevars and verify pointer identity on entry (~1 ns/cell), immediately invalidating on `nonlocal` mutations.
- **Polymorphic Inline Cache (PIC)**: Up to 4 argument-type specializations per code object. Value-guard deopts (e.g., `i64` overflow on an already-matched `(list,)` specialization) immediately fall back to `_PyEval_EvalFrameDefault` without thrashing recompilation.

## Tier 3 Compilation Pipeline (`src/zigaccel/tier3/`)

1. **Bytecode Lifter (`lifter.py`)**: Lifts CPython 3.12 `dis.get_instructions` directly from `PyCodeObject` (works without `.py` source files, handles PEP 709 inlined list comprehensions, `range`/`zip`/`enumerate`, fresh arrays `[val] * n`, cold `RAISE_VARARGS` blocks lowered to `deopt`, read-only closures, and self-recursion).
2. **Typed IR & Optimizer (`ir.py`, `optimizer.py`)**:
   - **Comprehension-to-Scalar Fusion**: Detects non-escaping `list_new` + `list_append` + `fresh_list_sum` patterns (PEP 709 `sum([expr for x in xs if pred])`) and rewrites them into a single unboxed scalar accumulator, cutting peak Python memory by **755×** (`807 KB → 1 KB`).
   - Constant folding, dead-code elimination, and GIL-release eligibility analysis.
3. **Zero-Compile Kernel Matcher (`kernel_matcher.py`)**: Recognizes common reductions (`sum(xs)`, `dot(xs, ys)`) and binds directly to precompiled `_zigaccel_core.abi3.so` kernels in `< 0.1 ms`.
4. **Header-Free Zig 0.14 Codegen & LRU Disk Cache (`codegen.py`, `compiler.py`)**: Emits standalone Zig using ~25 `extern fn` CPython C API declarations (skipping 50k-line `Python.h` parsing → **110–240 ms** cold compile, **1–2 ms** warm cache load via `dlopen`). Uses Zig 0.14 labeled switch (`sw: switch (bb)`) for arbitrary CFG lowering into LLVM-optimized machine loops.
