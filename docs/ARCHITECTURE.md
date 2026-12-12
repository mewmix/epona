# Architecture Deep Dive

`epona` implements a three-tier hybrid native acceleration architecture for CPython backed by two native extension modules:

1. **`_epona_core`** (CPython 3.11+ Limited API, `Py_LIMITED_API = 0x030B0000`): Portable Zig + C runtime requiring **zero Zig compiler on end-user machines**. Contains:
   - SIMD primitives (`native/core_simd.zig`), SIMD HTML escape (`native/text_kernels.zig`, `HtmlEscaper` + direct C-ABI capsule), Ethereum Keccak-256 / EIP-55 / RLP / EVM ABI codecs (`native/eth_kernels.zig`), and unboxed CSR graph kernels for NetworkX (`native/graph_kernels.zig`).
   - Mathematical reductions & native-resident wide integers (`native/math_wide.zig`): exact `i256` Faulhaber polynomial range sums, `O(log n)` 2-state linear recurrences, Euclidean floor sums, and 4-limb CIOS Montgomery `u256` `WideModRing`.
   - Compiler-free threaded Zig Typed-IR Register VM (`native/ir_vm.zig`) with strict load-time bytecode verification (`validate_vm_program` in `native/module_core.c`) and comptime-sized register frames.
   - Tier 2 recursive schema & binary descriptor engine (`native/schema_engine.zig`), provenance-carrying `VerifiedStr`, `LazyRecord`, zero-copy `Py_buffer` interoperability, and a bounded `std.Thread.Pool` with clean unload teardown.
2. **`_epona_hook` (`native/eval_hook.c`)** (version-specific CPython 3.11–3.15 extension; ordinary GIL-enabled builds): Uses selective per-function `vectorcall` interception (`PyFunction_Watch` on 3.12+) with zero-allocation C static bytecode screening (`native/py_frame_adapter.h`), Call-1 structural kernel matching (`native/fast_kernel_match.h`), PEP 523 frame evaluation fallback on 3.11, fine-grained dictionary/type/closure-cell invalidation guards, and a bounded representation-aware Polymorphic Inline Cache (PIC) supporting scalars, homogeneous sequences, and heterogeneous 2-tuples `(i64, list/tuple[i64|f64])`.

```mermaid
flowchart TD
    App["Unmodified Python Application / 3rd-Party Package"] --> Hook["Selective Vectorcall / PEP 523 Hook (_epona_hook)"]
    App --> T1["Tier 1: Zero-Import Lazy Hooks (Eth, HTML, NetworkX)"]
    App --> T2["Tier 2: Schema / JSON Schema / BinaryLayout"]

    Hook -->|"Ineligible / Cold / Blacklisted"| CPython["Stock CPython Interpreter (~1% tax)"]
    Hook -->|"Call-1 Fast Match"| Core["_epona_core (Direct C-ABI Capsules)"]
    Hook -->|"Hot Call + PIC Guards Pass"| Native["Zig IR VM / Math Kernel / Optional Zig JIT"]
    Native -->|"Deopt Before Side Effects (GUARD_FALLBACK)"| CPython

    Hook -->|"Compile Trigger"| Lifter["Bytecode -> Typed IR/CFG Lifter + Def-Init Check"]
    Lifter --> Opt["Optimizer: Comprehension Fusion, Leaf Inlining, Const-Fold, DCE"]
    Opt --> KM{"Matches Math / Structural Kernel?"}
    KM -->|"Yes"| Core
    KM -->|"No (Compiler-Free)"| VM["IR VM Lowerer (0.5-1.5 ms) -> _epona_core"]
    KM -->|"No (Zig JIT Enabled)"| Codegen["Zig 0.14 Codegen + Version-Isolated Disk Cache"]
    VM --> Native
    Codegen --> Native

    T1 --> Core
    T2 --> Core
```

## Lessons Extracted & Generalized from `ape-zig-research`

1. **Runtime Descriptors Match Comptime AOT Within 1–2%**: `ape-zig-research` proved that a flat `FieldDesc[]` loop retains 96–99% of monomorphized Zig `comptime` speed with zero per-schema compile latency. `epona` generalizes this to an arbitrary recursive `SchemaNode[]` flat arena (`native/schema_engine.zig`) covering Python types, dataclasses, TypedDicts, Pydantic v2 models, JSON Schema Draft 7/2019-09/2020-12, and variable-length binary protocols (`BinarySchema`).
2. **Unique `GUARD_FALLBACK` Sentinel**: Unlike Ethereum ABI decoders (which never return `None`), generalized Python functions and `Optional[T]` schemas legitimately return `None`. `_epona_core` allocates a unique singleton object `GUARD_FALLBACK` so zero-exception guard failures never collide with `None`.
3. **Provenance Tracking (`VerifiedStr`)**: Generalized from `VerifiedAddress` to a lightweight `str` subtype checked via O(1) `Py_IS_TYPE` pointer comparison, eliminating redundant ASCII/format re-validation across nested boundaries.
4. **Deferred Materialization (`LazyRecord`)**: Generalized from `LazyTransfer` to any `BinaryLayout`. `za_bin_scan_lazy` validates frame framing and records byte offsets in a single Zig pass; field `PyObject*`s are constructed on demand only for accessed fields.
5. **Pydantic and JSON Schema**: Single-item Pydantic overrides remain opt-in because the existing Rust implementation can be faster. The empirical ledger replaces earlier inequivalent comparisons with like-for-like validation and aggregation benchmarks. Tier 2 uses native descriptor arenas, with guarded fallback for unsupported schemas.
6. **No Python-Wrapper Regressions on C Stdlib Calls**: Wrapping CPython's C `binascii.unhexlify` in a Python dispatch shim regressed single-call latency to `0.16×` due to Python wrapper overhead (`~1 µs` on a `0.18 µs` C call). Likewise, single-call Limited-API wrappers for `wide_gcd`/`wide_isqrt` lose to CPython's internal C `math.gcd`/`math.isqrt` (`0.75×`/`0.20×`), whereas native-resident `WideModRing` operations deliver `7.6×–24.9×`. Auto-substitution targets pure-Python callables, C-level callables (`HtmlEscaper`), and coarse-grained native regions.

## Selective Vectorcall, PEP 523 Ownership & Guard Architecture (`native/eval_hook.c`)

- **Zero-Allocation Screening & Selective Vectorcall (3.12+)**: New Python functions are screened in C (`epona_code_static_screen`) without importing the Python Tier 3 frontend; ineligible functions keep CPython's stock vectorcall untouched, keeping unsupported-workload overhead within ~1–2%.
- **Zero Private Symbols & Chunk-Boundary Safety**: When `za_eval_frame` executes a specialized function natively on 3.11 or PEP 523 paths, it checks `frame->owner == FRAME_OWNED_BY_THREAD` and `(PyObject **)frame > &tstate->datastack_chunk->data[0]` so popping never touches `_PyStackChunk` allocation/freeing. Locals, `f_funcobj`, `f_locals`, and `f_code` are decref'd cleanly and `tstate->datastack_top` is restored to `(PyObject **)frame`, verified refcount-neutral across 20,000+ calls (`tests/test_eval_hook.py`).
- **Fine-Grained Event-Driven Invalidation**:
  - `PyDict_Watch` on module `f_globals` filters against a watched set of **actually referenced global key names** so mutations to unrelated module globals trigger zero spurious invalidations.
  - `PyDict_Watch` on `f_builtins` detects any builtin shadowing in O(1).
  - `PyType_Watch` detects class/method monkey-patching in O(1) (3.12+).
  - Closure-cell guards snapshot `PyCell_GET(cell)` pointers for captured read-only freevars and verify pointer identity on entry (~1 ns/cell), immediately invalidating on `nonlocal` mutations.
- **Polymorphic Inline Cache (PIC)**: Up to 4 representation-aware specializations per code object (`ELEM_KIND_INT`, `ELEM_KIND_FLOAT`, and `ELEM_KIND_TUP2_I64_*`). Value-guard deopts immediately fall back to CPython without thrashing recompilation.

## Tier 3 Compilation Pipeline (`src/epona/tier3/`)

1. **Bytecode Lifter (`lifter.py`)**: Normalizes CPython 3.11–3.15 bytecode using target-interpreter `dis` metadata through `bytecode_frontend.py` (works without `.py` source files, handles PEP 709 inlined list comprehensions on 3.12+, `range`/`zip`/`enumerate`, fresh arrays `[val] * n`, `list(range(...))`, slicing (`[:]`, in-place `[:k+1] = [k::-1]`), bound `append`/`pop`/`insert`, cold `RAISE_VARARGS` blocks lowered to `deopt`, read-only closures, self-recursion, bounded scalar leaf inlining, and a forward must-be-initialized definite-assignment CFG verifier preserving `UnboundLocalError`).
2. **Typed IR & Optimizer (`ir.py`, `optimizer.py`)**:
   - **Comprehension-to-Scalar Fusion**: Detects non-escaping `list_new` + `list_append` + `fresh_list_sum` patterns (PEP 709 `sum([expr for x in xs if pred])`) and rewrites them into a single unboxed scalar accumulator, cutting peak Python memory by **755×** (`807 KB → 1 KB`).
   - Constant folding, dead-code elimination, sequence streaming, and GIL-release eligibility analysis.
3. **Zero-Compile Mathematical & Structural Kernel Matcher (`kernel_matcher.py`)**: Matches verified affine range sums, Euclidean floor sums, Faulhaber degree-2/3 polynomial range sums, `O(log n)` 2-state linear recurrences, zip dot products, filtered reductions, enumerate early-exit searches, and byte counting against precompiled `_epona_core` capsules. Complete kernels take precedence over local scalar-evolution rewrites. Wildcard operand plans distinguish integer literals and guarded parameters. The runtime rechecks eligibility after a successful rewrite.
4. **Compiler-Free Zig Typed-IR Register VM (`vm_compiler.py`, `native/ir_vm.zig`)**: Lowers `IRFunction`s into verified 8-byte VM instructions executed with Zig 0.14 labeled-switch threading. Block-local liveness can place proven snapshots and single-use results in shared slot and register cells. The compiler retains separate storage for programs that cannot use the shared layout. [Register allocation research](research/VM_REGISTER_COALESCING.md)
5. **Optional Zig Codegen & Persistent Cache (`codegen.py`, `compiler.py`)**: When a Zig 0.14.1 compiler is enabled, emits native shared libraries with version-isolated disk caching. Cold admission estimates per-call work, boundary and allocation cost, and compilation amortization at observed hotness. `analyze()` reports the predicted backend and its reason. Runtime telemetry records the actual selection and any rejection.

The [guarded region path](research/UNBOXED_REGIONS.md) shares typed registers across bounded helper calls. It eliminates nonescaping numeric products, reads fixed-width fields directly from bytes and verifies the identities of final results before attaching a guarded VM capsule. Exact dictionary rows use the same field reads over a private buffer populated under the GIL. A private append-only integer list used for sum and length can become two scalar slots.

The prepared set matcher (`prepared_sets.py`) recognizes complete PEP 709 comprehensions and eligible append loops on the running interpreter. The hook validates exact CPython set tables under the GIL and reuses their stored hashes. The limited-ABI core receives compact IDs and normalized pair indices. The common Zig algebra uses dense SIMD, sorted sparse merge or galloping, and sparse/dense membership. Intersection batches can also select exact requested entries of the binary incidence Gram matrix. Admission estimates the cost of preparation before building the shared universe. Every invocation guards mutable inputs and global bindings, and the existing Tier 3 dispatch records a hit only when the region returns its result.

The [indexed aggregation matcher](research/INDEXED_AGGREGATION.md) shares the prepared region signature and collection guard. The [immediate admission path](research/IMMEDIATE_MATH.md) checks bounded hints about sequence sizes, iterators, generator children and range operands after the direct C matcher. It can invoke the existing Tier 3 callback in a mode limited to complete mathematical matches. A miss leaves ordinary hot admission available. The shared reduction frontend normalizes the inner arithmetic or predicate and verifies a single complete candidate, including any generator child. Only a full match with compatible constants, locals, names and exception cleanup can attach a plan. This form excludes range constructors and recurrence kernels. The hook owns exact object validation and the per-call key table. The limited-ABI core passes numeric arrays to Zig for indexed or factored reduction, then frees the snapshot on every exit.

With `enable_guarded_objects=True` on CPython 3.12, the typed frontend can lift complete boxed lookup paths. The eval hook checks exact types and interpreter version tags, reads eligible instance storage under the GIL, and preserves result identity. The native-capsule dispatcher falls back before invoking a Python callback or changing application state. [Guarded object lookup qualification](research/GUARDED_OBJECT_LOOKUP.md)

See [compatibility](COMPATIBILITY.md), [limitations](LIMITATIONS.md), the [empirical ledger](../benchmarks/empirical/OPTIMIZATION_LEDGER.md), and the [competitive ledger](../benchmarks/competitive/COMPETITIVE_LEDGER.md) for full scope, measured checkpoints, and remaining work.

