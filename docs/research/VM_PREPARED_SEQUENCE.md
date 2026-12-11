# Invocation-scoped prepared VM sequences

The committed spectral-norm census reported 676,000 dense unbox operations and 5,200 VM row entries per workload call. Each 130-row matrix pass presents the same boxed list to all 130 independent row evaluations. This makes repeated unboxing the first recoverable cost to isolate. The probe inspects that cost without changing the shared-frame allocator, arithmetic order, VM instruction handlers, release build, or shipped dispatch.

## Prepared mapping

The native research build adds a bounded prepared map over an explicitly selected eligible VM capsule. It verifies a single `(i64, sequence)` argument and a scalar float return. Exact lists and tuples are checked all the way through the existing dense-unbox routine. No recursive program, fresh-list slot or stream handle enters the map. The shared frame is reused for each scalar row. The GIL protects the sequence snapshot until every row completes, and there are no Python calls or partial output values during that work. Each separate invocation reacquires its own snapshot. The diagnostic Python adapter validates IR assumptions and inlined-code dependencies, and follows the existing Python mapping on unsupported representations or native deopt.

The same-source control batches the same number of rows behind the same Python-to-native boundary while deliberately dropping and re-unboxing the dense representation between rows. Only the reuse flag changes between the control and candidate. The transparent generalized-Newton engine uses the unchanged pyperformance Python worker. PyPy is the existing JIT-enabled comparator. Tests cover exact results, mutation between invocations, mixed types, huge integers, oversized input, invalid capsules, callback-free deopt replay and inlined-helper invalidation. The ASan/UBSan and Zig Debug build passed the same checks.

## Decision

Seven fresh-process blocks gave a paired **1.36×** warm gain over the batched re-unboxing control and **1.47×** over the transparent generalized VM. Warm unboxing fell from 676,000 elements per workload call to 5,200, a 130-fold reduction. Both batched engines still executed 5,200 interpreted native rows per call. The prepared engine took 17.05 ms median warm and 327.40 ms median across the full process. PyPy took 8.39 ms and 481.43 ms respectively. Its median paired warm lead was **2.05×**, down from 3.41× in the prior checkpoint. An earlier paired pass measured a 2.29× remaining gap, so the gap should be read with this host's timing variation. [Earlier paired pass](../../benchmarks/competitive/results/vm-prepared-initial.json.gz)

| Engine | Median first call, ms | Median warm call, ms | Median complete process, ms |
| --- | ---: | ---: | ---: |
| Stock CPython | 106.89 | 108.42 | 1125.85 |
| Transparent generalized VM | 33.63 | 23.57 | 384.80 |
| Batched VM with repeated unboxing | 30.31 | 23.12 | 388.81 |
| Batched VM with one snapshot per pass | 22.53 | 17.05 | 327.40 |
| PyPy 8.0.1 | 39.50 | 8.39 | 481.43 |

**Keep the prepared map as a research prototype.** Reduced unboxing narrows the warm gap. The adapter uses explicit per-workload registration and the observed performance is from one application. The branch records the remaining VM work through the benchmark results without enabling a shipped dispatcher. [Paired spectral norm samples and event counts](../../benchmarks/competitive/results/vm-prepared-sequences.json.gz)

Build via `build_prepared.py OUTPUT` using the existing Zig and CPython environment. Use `OUTPUT/src` as the package path for `newton`, `prepare-control`, and `prepare-once` in `bench.py`. Select `--case spectral_norm` and add the stock and PyPy interpreters for the complete comparison. Run `prepared_contracts.py` against either the regular build or `build_prepared.py OUTPUT --sanitize`.

## Transparent integration

`enable_prepared_sequences=True` uses the existing Tier 3 hot-function hook and guarded PIC to recognize CPython 3.12's inlined comprehension for indexed calls over a common sequence. Both `range(len(seq))` and `range(len(list(seq)))` are recognized using structural bytecode and exception-table checks. The row body must compile to a read-only scalar VM and its inlined dependencies are revalidated. The bounded polymorphic region can serve more than one row function with the same representation. The native snapshot remains scoped to a single prepared invocation. Unsupported bytecode versions, tracing and monitoring, GC callbacks, mixed representations, failed or changed callees, and deoptimization return to the regular Python execution path.

The unchanged spectral norm worker recorded 160 prepared invocations and 20,800 native row evaluations across four warm workload calls in every paired sample. The integrated version reached **1.56×** versus the flag-off prepared path (with scalar evolution on for both) and **1.04×** versus the explicit research adapter. All process results matched bitwise. The targeted integration tests exercise unrelated row functions, representation changes and inlined helper mutation, callback fallback, and changes to input contents between calls. This checkpoint accepts the CPython 3.12 experimental flag. Additional bytecode shapes and Python versions require qualification. [Paired results and native region counts](../../benchmarks/competitive/results/integration-prepared.json.gz)
