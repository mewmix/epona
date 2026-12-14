# Epona — Semantic IR and Interprocedural Optimization Frontier

**Branch:** `research/semantic-optimization-frontier` (branched from qualified Phase 0 checkpoint `5475d18` on `research/generalized-execution-coverage`).

**Mission:** Evolve Epona from syntactic bytecode-witness matching into a transparent semantic optimizing runtime for CPython—discovering computational structure across unmodified Python loops, comprehensions, generators, and helper functions, eliminating unnecessary computation algebraically and algorithmically, and dispatching mathematically equivalent operations to existing and reusable native backends while keeping CPython as the semantic authority.

---

## 1. Phase 1 — Architectural Audit of Existing Semantic Infrastructure

### 1.1 Inventory of Existing Optimization Mechanisms

| # | Mechanism | Primary Modules | Representation | Native Backend | Default State | Current Scope & Limits |
|---:|---|---|---|---|---|---|
| 1 | **Tier 1 Native Substitution** | `tier1/registry.py`, `app_hooks.py`, `eth_hooks.py`, `json_backend.py`, `_stdlib.py` | Lazy `sys.meta_path` module hooks + version/fingerprint guards | `_epona_core` Zig SIMD, `eth_kernels.zig`, `text_kernels.zig`, `graph_kernels.zig`, `stats_exact.zig`, `dataclass_fast.h`, `csv_fast.h` | Core Tier 1 on; `enable_library_pipelines=False` | Library/stdlib boundary replacement; no cross-function user-code analysis |
| 2 | **Tier 2 Schema & Dataflow** | `tier2/descriptors.py`, `schema_arena.py`, `binary_schema.py`, `jsonschema_hook.py`, `pydantic_hook.py` | Flat `SchemaNode[]` arena + `BinaryLayout` descriptors | `schema_engine.zig`, `LazyRecord`, `VerifiedStr` | `enable_tier2=True`; Pydantic single-item opt-in | Structural validation & binary framing; `json_region.py` bridges into `MomentIR` |
| 3 | **Tier 3 Typed SSA/CFG IR** | `tier3/bytecode_frontend.py`, `ir.py`, `types.py`, `lifter.py`, `optimizer.py`, `vm_compiler.py`, `codegen.py` | Typed SSA registers (`IRInst`), mutable `IRSlot`s, CFG `IRBlock`s, `TypeKind` lattice | `ir_vm.zig` (8-byte threaded register VM) + optional Zig 0.14.1 JIT | `enable_tier3=True`, `enable_ir_vm=True` | Single-function scalar/sequence loops + bounded straight-line leaf inlining (<=4 calls, <=128B, no control flow, no closures) |
| 4 | **Scalar Evolution** | `tier3/scalar_evolution.py` | Multivariate `Fraction`-coeff polynomial map over loop induction variable `IV` | Rewrites `IRFunction` -> `kernel_matcher.py` or `ir_vm.zig` | `enable_scalar_evolution=False` | Fixed 4-block CFG loops only (`range` or `enumerate`), degree <= 3 |
| 5 | **Algebraic Reductions & Moments** | `tier3/reductions.py`, `moments.py`, `moment_ir.py`, `aggregation.py`, `lifting.py` | `MomentIR` (degree <= 2 in `(1, v, q, v², vq, q²)`, <= 3 piecewise cuts) + compiler bytecode witness | `aggregation.zig` (`za_aggregate` `i256`), `math_wide.zig` (Faulhaber/recurrence) | Active via `math_callback` & Tier 3 | Exact source-template witness match (`_signature(witness) == expected`); rejects helper calls, local temporaries, or reordered expressions |
| 6 | **Guarded Object Execution** | `lifter.py:lift_guarded_lookup`, `native/guarded_lookup.h` | Specialized CFG for 1–2 attribute + subscript dict lookups | `eval_hook.c` / `guarded_lookup.h` | `enable_guarded_objects=False` | CPython 3.12 only; narrow lookup shape |
| 7 | **Record-Loop Execution** | `tier3/record_loop.py`, `native/record_loop.h`, `native/record_loop.zig` | 32-register linear bytecode (`0..7` projected fields + ordered arithmetic) | `record_loop.h` + `record_loop.zig` | `enable_record_loops=False` | CPython 3.12 only; 1-arg loops over records/dicts/tuples/floats; at most 1 zero-arg monomorphic method inline |
| 8 | **Generator Fusion** | `tier3/record_loop.py` (`enable_generator_fusion`), `tier3/reductions.py`, `tier3/optimizer.py` (PEP 709 list comp fusion) | Separate patterns in `record_loop.py`, `reductions.py`, and `optimizer.py` | `record_loop.zig`, `aggregation.zig`, `ir_vm.zig` | `enable_generator_fusion=True` (when record loops enabled) | Fragmented across 3 distinct implementations |
| 9 | **Prepared Sequences** | `tier3/prepared.py`, `ir_vm.zig:za_vm_prepared_map` | Hardcoded PEP 709 comprehension signature `[fn((i, seq)) for i in range(len(seq))]` | `ir_vm.zig` | `enable_prepared_sequences=False` | CPython 3.12 only; single exact bytecode template |
| 10 | **Relational & Set Algebra** | `tier3/prepared_sets.py`, `tier3/scan_relational.py`, `native/set_algebra.zig`, `set_gram.zig`, `scan_relational.zig` | Exact bytecode witnesses for set ops, prefix scans, range sum/min/max, group-by, monoids, filter-map | `set_algebra.zig`, `set_gram.zig`, `scan_relational.zig` | `enable_set_algebra=True`, `scan_relational` active | Exact syntactic witness matching; misses helper calls, renamed/reordered expressions, and loop/comprehension equivalences |
| 11 | **Exact Convolution & NTT** | `tier3/convolution.py`, `native/ntt.zig` | 15 exact source templates + 3.12-only symbolic `_normalized_linear` | `ntt.zig` (6-prime CRT, Shoup R4 SIMD, sparse direct, Karatsuba, Overlap-Add) | Templates active; `enable_normalized_convolution=False` | `_normalized_linear` is locked to one 3.12 `enumerate` loop skeleton |
| 12 | **Guarded Object VM** | `tier3/object_vm.py`, `native/object_vm.h` | 64-reg boxed/tagged `ObjVal` VM with attr/method/call ICs and per-input cost trials | `object_vm.h` (threaded/portable C VM) | `enable_object_vm=False` | **Disabled by default** — negative geomean (`0.918×` warm) vs CPython 3.12 PEP 659 |
| 13 | **Adaptive Admission** | `native/eval_hook.c`, `tier3/admission.py`, `tier3/profitability.py` | C static screen + `call_count`/`loop_threshold` + 16/64-miss backoff + cost-utility model | `eval_hook.c` selective vectorcall & PIC (4 slots) | Active | `profitability.py` only evaluates `IRFunction`, not `MomentIR`/convolution/set/scan/incremental plans |
| 14 | **Partial Execution** | `tier3/partial.py`, `native/partial_312.h` | Straight-line float prefix lifted via `lifter.py` with CPython frame resume | `ir_vm.zig` + `partial_312.h` | `enable_partial_execution=False` | CPython 3.12 only; 0% exposure on pyperformance/Ape |

### 1.2 Duplicated Implementations Identified

| Concern | Current Duplications Across Codebase | Concrete Architectural Debt |
|---|---|---|
| **Bytecode normalization** | 4 implementations: `bytecode_frontend.normalize_bytecode` (3.11–3.15 `dis`), `fast_dis.get_instructions` (3.12-only zero-`dis` decoder), raw `dis.get_instructions` in `prepared.py`/`convolution.py`, raw `co_code` scanning in `eval_hook.c`/`fast_kernel_match.h` | `fast_dis.py` is 3.12-only while `bytecode_frontend.py` imports `dis` (~6 ms); recognizers diverge on 3.11–3.15 opcode encodings |
| **Expression analysis** | 6 implementations: `lifter.py` stack machine, `moments.py:_expression`, `reductions.py:_term`, `scalar_evolution.py:expression`, `record_loop.py:expression`, `convolution.py:_normalized_linear` | Each handles a different subset of ops/temporaries; none share canonical expression DAGs or algebraic equivalence |
| **Type inference** | 4 implementations: `types.py:observe_value_type` + `TypeKind`, `lifter.py` abstract types, `record_loop.py` field kind tags (`0..3`), `object_vm.py` `ObjVal` runtime tags | No shared representation of exact Python `int` vs bounded `i64` vs IEEE `f64` vs rational vs modular domains |
| **Alias & escape analysis** | 3 ad-hoc checks: `optimizer.py:fuse_list_sum_comprehensions`, `lifter.py:_verify_products` (virtual object escape), `record_loop.py` `computed`/`readonly` sets | No unified escape/aliasing/mutation/identity summary across functions or loops |
| **Guard construction** | 5 separate patterns: `lifter.py` (`lift_assumptions` + `dependencies`), `reductions.py:bindings_valid`, `prepared.py:_dependencies_valid`, `eval_hook.c:compile_dep_vec`, `record_loop.py` manual builtin checks | Helper defaults, closures, class `__dict__`/MRO mutations, and nested callees are not uniformly guarded |
| **Dependency tracking** | Split across `ir.watched_globals`, `ir.dependencies`, `ir.lift_assumptions`, `reductions.dependencies()`, `scan_relational.watched_globals`, `convolution.watched_globals` | No single `GuardSet` object that compiles cleanly to both `eval_hook.c` C-level `DepCheck` vectors and Python-wrapper guards |
| **Effect analysis** | Implicit / scattered: `optimizer.py:pure_ops`, `lifter.py:_INLINE_OPS`, `record_loop.py` decline rules, `moments.py` whitelist | No interprocedural effect summary (pure, read-only, allocates-local, may-raise, mutates-state, unknown) |
| **Profitability estimation** | 4 disconnected models: `profitability.py` (for `IRFunction`), `set_adaptive.h` (for prepared sets), `ntt.zig` (for convolution crossover), hardcoded `128 <= n <= 262144` in `pipeline.py` | No unified cost planner comparing algorithmic complexity ($O(1)$ vs $O(\log n)$ vs $O(n)$ vs $O(n \log n)$ vs $O(nm)$), conversion cost, memory, and hardware vector width |
| **Native kernel selection** | Sequential `if` waterfall in `pipeline.py:_on_compile_trigger` (lines 130–216) + separate `kernel_matcher.py` | First syntactic recognizer wins even if a lower-complexity algebraic/algorithmic kernel exists; helper functions block all syntactic recognizers |

### 1.3 Extension Strategy (No Parallel Replacement IR)

Rather than replacing `IRFunction` or `MomentIR` with a parallel compiler stack, we extend Epona's existing Tier 3 pipeline with a **composable Guarded Semantic Layer** (`src/epona/tier3/semantic/`) that sits **between** normalized bytecode (`bytecode_frontend.py`) / interprocedural call-graph extraction and Epona's existing execution backends (`aggregation.zig`, `math_wide.zig`, `scan_relational.zig`, `ntt.zig`, `set_algebra.zig`, `ir_vm.zig`, `record_loop.zig`, and selective new reusable kernels):

```mermaid
flowchart TD
    BC["Normalized Bytecode (3.11-3.15 bytecode_frontend.py)"] --> IP["Interprocedural Analyzer & Call Graph\n(guarded function/closure/method resolution, effect summaries, bounded inlining)"]
    IP --> SIR["Guarded Semantic IR (extends IRFunction & MomentIR)\nExpressions, Domains, Reductions, Maps/Filters, Recurrences,\nPolynomials, Sets, Relational, Tensors, Effects, GuardSet"]
    SIR --> RW["Bounded Algebraic Rewriter\n(canonical forms, affine/poly expansion, CSE/DCE, fusion,\nindex transforms, predicate & domain simplification;\nstrict exact-int vs i64 vs IEEE-f64 vs rational vs mod semantics)"]
    RW --> PLAN["Cost- & Hardware-Aware Algorithm Planner\n(complexity class, input size, sparsity, bounds, SIMD width, cache/RSS)"]
    PLAN -->|"O(1) / O(log n)"| MATH["Existing math_wide.zig\n(Faulhaber, affine, floor-sum, 2x2 recurrence)"]
    PLAN -->|"O(n+m) Moments / Group"| AGG["Existing aggregation.zig\n(MomentIR quadratic, piecewise, grouped, vector, distance, inversions)"]
    PLAN -->|"O(n log n) / Sparse"| NTT["Existing ntt.zig & scan_relational.zig\n(Direct/Sparse/Karatsuba/NTT/CRT, prefix scans, segtrees, groupby)"]
    PLAN -->|"Bit-parallel / Geom / DP / Tensor"| FRONT["Reusable Frontier Kernels\n(reachable from unmodified Python via Semantic IR)"]
    PLAN -->|"Opt-in Incremental"| INC["Guarded Incremental Engine\n(versioned/immutable delta maintenance, disabled by default)"]
    PLAN -->|"Fallback / General Scalar"| VM["Existing IRFunction -> ir_vm.zig / Zig JIT / Stock CPython"]
```

**Research design goals, subject to the qualification below**
1. Every existing Tier 1, Tier 2, and Tier 3 path, API (`epona.install`, `AccelConfig`, `analyze_callable`, `epona lab`), and CPython 3.11–3.15 compatibility stays intact.
2. `GuardSet` compiles to Epona's existing `eval_hook.c` watchers (`watched_global_keys`, `watch_builtins`, `watched_types`, `dependencies` -> `DepCheck`, closure guards) plus exact function-code/defaults/globals/closure/class checks.
3. No speculative execution that could duplicate observable side effects on fallback; every rewrite rule states explicit applicability, guards, semantic equivalence, cost, and fallback.
4. All analysis depth, rewrite steps, expression graph size, and inlining budgets are strictly bounded.
5. Experimental capabilities (`enable_incremental`, `enable_object_vm`, etc.) remain opt-in / disabled by default.

---

## 2. Semantic frontend and effects

The [research checkpoint](https://github.com/mewmix/epona/tree/a8cafa687822fbacb58158163f7d1ccdc693bce5/benchmarks/competitive/semantic) contains the original runs. The diagram above describes the design explored there. The integration admits a smaller set. It checks the argument layout, names, supported types, size and builtin bindings before loading semantic analysis. Accepted default shapes require whole-function bytecode witnesses on CPython 3.12. Similar-looking code with extra return processing must decline.

## 3. Bounded calls and dependency tracking

The analyzer limits helper depth to three, inlining to eight calls and callee bytecode to 192 bytes. It records global, builtin, code, default, closure and receiver assumptions. Descriptor probing must avoid executing user code. General helper substitution and receiver specialization remain experimental because mutation or a second observable read can invalidate a seemingly pure expression.

## 4. Algebraic rewriting

The research implementation normalizes integer polynomials with limits of degree three and 24 terms. It handles reduction and moment forms, invariant expressions and generator pipelines. These general transformations remain behind the experimental switch. Floating-point sums retain CPython operation order. The sliding sum path declines floats.

## 5. Planning and dispatch

The planner chooses existing backends using the observed shapes and estimated work. The production gate requires an estimated speedup above one and valid dependencies. Runtime witnesses and guards remain necessary after planning. Eligibility alone provides no performance evidence.

## 6. Incremental experiment

The archived immutable tuple benchmark measured 0.0741 ms for 20 reuse queries against 2.7744 ms for native recomputation. On 50 mutations, scanning the mutable list took 39.9332 ms against 7.2336 ms for native recomputation. The faster versioned series requires an explicit representation. Incremental execution remains off.

## 7. Native kernels

The candidate admits Hamming distance on homogeneous byte sequences or ASCII strings, verified two-row edit distance, integer 2D radius counting and sliding windows. Exact integer checks, first-winner identity, NaN fallback and checked spatial bounds matter independently of hit counts. The SOS transform and additional convolution spellings remain experimental. Existing mainline convolution dispatch stays available.

## 8. Admission and cost

The original table reports 56.49 ms for rolling maximum and 62.90 ms for edit distance at first compilation. Fresh interpreter probes show that cold imports dominate the instrumented stages. The integration avoids that cost on unsupported helpers, retains the shared process limits and defers small batches. See the [phase timings](INTEGRATION_QUALIFICATION.md#admission-cost).

## 9. Frozen application panel

The 22 fixed workloads include negative controls and use deterministic inputs. The original stock profile fixes the call counts for the new comparison. The old harness used hot and loop thresholds of two, disabled Zig JIT and measured research modes. Its published values describe that configuration only.

## 10. Archived ablations

| Mode | Warm geometric mean | Process geometric mean | Reported profitable cases |
| --- | ---: | ---: | ---: |
| Generalized baseline | 1.3772× | 0.8337× | 4 |
| Semantic frontier | 30.8069× | 1.2673× | 18 |
| Semantic analysis off | 1.3884× | 1.0493× | 4 |
| Rewriting off | 6.0772× | 1.0214× | 10 |
| Incremental on | 36.5423× | 1.2821× | 18 |

The archived graph set overlap, AST evaluation and strict float cases lost process time at 0.760×, 0.909× and 0.801× respectively. The archived 93.7% weighted coverage uses stock workload costs. It cannot establish native CPU occupancy.

## 11. Differential evidence

The retained suite includes a 200-case randomized oracle with positive native-hit assertions and tests for globals, closures, replacement code, defaults, methods, GC, weak references and threading. The integration adds default-installation probes for identity, overflow boundaries, observers, side effects and size recovery. The opt-in suite still misses required hits on CPython 3.11. See the [interpreter matrix](INTEGRATION_QUALIFICATION.md#verification).

## 12. Production decision

Keep broad interprocedural and algebraic plans experimental. The public configuration preserves the original hot threshold of 16, loop threshold of two and optional Zig JIT. The [current comparison](INTEGRATION_QUALIFICATION.md#performance) uses the installed wheel in a compiler-free environment. Source fixtures and the original archives remain at their pinned revisions.
