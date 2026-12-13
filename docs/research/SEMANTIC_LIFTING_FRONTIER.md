# Mathematical exposure and semantic lifting

**Decision — keep expanded recognition experimental.** Three unchanged upstream functions from different projects had repeatable warm gains on integer inputs. One enclosing workload, TheAlgorithms DBSCAN, also won convincingly at process scale. Exact representation and the frequency of reuse determined whether the gain survived startup. There is no evidence here of general Ape, graph, symbolic algebra or evolutionary application acceleration.

The branch starts at `ed85fb7`. The [raw measurements](../../benchmarks/competitive/results/lifting/), [benchmark code](../../benchmarks/competitive/lifting/), [ledger](../../benchmarks/empirical/OPTIMIZATION_LEDGER.md) and [original algebraic panel](ALGEBRAIC_COMPLEXITY_FRONTIER.md) separate discovery, diagnostics, timing and historical controls. No upstream workload edits, runtime dependencies, new math kernels or cryptographic substitutions were introduced.

## Exposure in upstream code

CPython 3.12.14 on Linux x86-64, precompiled Epona with Zig JIT and disk cache disabled. Values below are medians over seven randomized blocks of fresh processes. Each arrow goes from stock to candidate. Speedups divide stock time by candidate time. Each process includes startup, imports, fixture creation, the first call, repeated calls, checking and shutdown. It includes Epona installation and stats collection where applicable. First and warm times exclude setup. Peak RSS is per process. The same serialized result digest was required across stock, baseline and candidate in all 168 timed workers.

| Unchanged workload | First µs | Warm µs | Warm speedup | Process ms | Peak MiB | Target hits per process |
|---|---:|---:|---:|---:|---:|---:|
| TheAlgorithms DBSCAN, 60 × 768 integers | 221692 → 57566 | 220478 → 53007 | 4.16× | 702.66 → 212.47 | 11.0 → 12.8 | 14,400 |
| Data Science from Scratch dot, 4,096 ratings | 136 → 2509 | 137.51 → 57.81 | 2.38× | 48.14 → 48.29 | 11.3 → 13.6 | 129 |
| DEAP sphere, 4,096 integer entries | 88 → 3270 | 92.71 → 29.61 | 3.13× | 41.70 → 39.50 | 11.0 → 12.6 | 129 |
| SymPy multiplicities, replicated rows | 42 → 1149 | 42.81 → 35.76 | 1.20× | 279.89 → 285.90 | 46.2 → 47.8 | 129 |
| DBSCAN, 60 × 8 integers | 3952 → 4454 | 3897 → 4403 | 0.88× | 41.07 → 46.23 | 11.0 → 11.8 | 0 |
| DBSCAN, 60 × 768 floats | 309202 → 320185 | 307962 → 318336 | 0.97× | 976.12 → 1007.90 | 12.9 → 14.3 | 0 |
| DEAP eaSimple, 24 individuals × 3 generations | 17492 → 17720 | 17963 → 18888 | 0.95× | 158.36 → 164.63 | 31.3 → 32.6 | 0 |
| SymPy original isolation rows | 1.77 → 2.38 | 0.254 → 0.292 | 0.87× | 256.62 → 268.21 | 46.3 → 47.7 | 0 |

The baseline recorded zero target hits throughout. Positive cases each had a Tier 3 `aggregation:moments` record and won warm in seven of seven blocks. Process wins were 7/7 for DBSCAN, 3/7 for dot, 6/7 for sphere and 4/7 for replicated rows. Baseline process medians in this order were 698.42, 56.15, 48.28 and 278.66 ms. The measured dot and sphere gains apply to the functions. Neither establishes a project-wide gain.

* [DBSCAN](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/machine_learning/dbscan.py) calls the original Euclidean distance helper 4,800 times per clustering. The first clustering includes cold admission. Three full clusterings per process returned identical labels. The 3.31× process gain applies to seeded high-dimensional integer data. Neighborhood selection and the number of pairwise calls are unchanged.
* [Dot](https://github.com/joelgrus/data-science-from-scratch/blob/d5d0f117f41b3ccab3b07f1ee1fa21cfcf69afa1/scratch/linear_algebra.py) retains its length assertion. Sphere returns a one-tuple. Both process tests call the original function 129 times. DEAP 1.4.4's separate evolutionary run uses its standard list subclass carrying fitness. It calls sphere 81 times per run and gets no hits. Population contents, fitness and logbook were compared.
* SymPy 1.14.0 supplied real isolation rows for `(z²−2)²(z−1)`. Replication by 512 tests projection cost. This stress result receives no application credit. The original short list declines.

### Where time goes

Separate stock process-CPU profiles sum exclusive target and directly nested generator time. The parent alone is shown to expose generator accounting. Preparation uses a diagnostic-only C shim calling the same private provider and freeing its allocation, seven batches of 100 operations. The DBSCAN probe prepares one pair. The timing in the table above already includes preparation.

| Target | Stock exclusive parent | With generator | One snapshot µs |
|---|---:|---:|---:|
| euclidean_distance in integer DBSCAN | 0.49% | 51.2% | 9.29 |
| dot | 0.43% | 48.2% | 47.88 |
| sphere | 0.38% | 46.8% | 24.56 |
| _count_roots on replicated rows | 1.06% | 47.0% | 33.66 |

These are shares of an instrumented run. Generator resumes distort cProfile and builtin summation accounts for additional CPU. They cannot bound the speedup of the complete substitution. No profiler ran in timed workers. Public numeric functions also accept floating inputs where this rewrite intentionally declines.

## What prevented admission

[Attribution](../../benchmarks/competitive/lifting/attribute.py) preserves the original code location, stage, category and reason for 957 ranked observations at `6386f77`. It maps 4,597 observations from the algebraic profiles to bytecode by qualified name and line. A coarse screen flagged 301 functions with multiple loops or generators or a sum reference. These counts include repeated frames across workloads. One label per observation is a review hypothesis. Execution stage, observed values and measured hits take precedence.

| Primary boundary | Workload frontier | Algebraic frontier |
|---|---:|---:|
| Callback or dynamic dispatch | 316 | 1,949 |
| Container representation | 188 | 477 |
| Element representation | 127 | 1 |
| Field projection | 30 | 279 |
| Iterator | 88 | 237 |
| Control flow | 158 | 11 |
| Mutation | 2 | 1,187 |
| Efficient existing algorithm | 0 | 3 |
| Insufficient evidence of work or cost rejection | 45 | 453 |
| Already native | 3 | 0 |

The profiles do not establish operand width. That required direct observations in the ABI experiment. The three existing hits are range sum, affine range and sequence sum controls. Most of the remaining time requires dynamic Python execution, native extensions or I/O.

The public discovery set exercised Empyrical drawdown, pandas rolling windows, IntervalTree queries over coordinate intervals, SciPy ranks, Python distances and rating vectors, DEAP, SymPy, permutations, constraint solving, Cerberus validation, Bitcoin serialization, weighted floating expectation, local Ethereum ABI data and signing. Inputs are deterministic research fixtures. The interval exercise uses a general indexed tree and synthetic coordinates, without a full genomics application. Array reductions already use optimized backends. Search, validation and iterator consumers carry mutable state. See `discovery.json` and `eth.json` for executed frames and `inspected.txt` for the wider inspection pool. Inspection alone earns no exposure credit.

**Graphs and bindings.** Replayed the NetworkX 3.7 graph factory and RDFLib 7.4.0 grouped SPARQL query. NetworkX executed 7,680 mapping-view intersections over custom adjacency storage and 1,928 triangle generator call/resume events. Exact dictionary views cannot replace these mapping callbacks. RDFLib executed 1,600 aggregator updates on binding objects and 72 aggregate-join call/resume events. Binding lookup, projection, mutable accumulators and yielded results are observable. Both returned the expected results. Neither received a set or aggregation plan. Pre-extracted sets in the control panel are a separate domain.

## Mechanism and limits

The bounded matcher reconstructs one candidate and compares its compiler-generated bytecode, slots, constants, names, flags and exception tables to the original reduction. It never runs the witness. The existing dependency watches cover builtin resolution. Full-function substitution requires exact storage, a bounded cost guard, valid dependencies and no conflicting tracing, monitoring or GC callbacks. A failed proof returns control to Python before user arithmetic, iteration or field callbacks.

* For a single reduction, evaluate the existing degree-two projection at query zero. With weights this computes the sum of each weight times the projected value. A dot product uses the other column as weights. A squared distance prepares checked signed differences, then uses the second moment. Length assertions, mismatch exceptions and truncating zip semantics follow the verified spelling. The terminal power 0.5 stays in Python. No floating reassociation occurs.
* For an integer column the coefficients multiply count, first and second moments. At most 262,144 rows and signed 64-bit entries give a second moment of at most 2^144. An additional signed 64-bit weight raises this bound to 2^207. Existing weighted coefficient guards cap magnitude at 2^22. Six such terms fit the signed 256-bit projection. Unweighted signed 64-bit coefficients also fit. Out-of-domain operands and overflowing differences decline. Exact ranges use the original checked polynomial range substitution.
* One stable path can select up to two constant fields from exact tuple/list storage or exact string-key dictionaries. Fixed arity unpacking can project one position while ignoring heterogeneous fields. Fresh snapshots observe replacement and missing keys on every call. The batched dictionary witness supports squared error. Arbitrary record joins, interval projections and every possible tuple spelling remain outside the proof. Named tuples, slots, properties, mapping subclasses and arbitrary descriptors require further lookup and lifetime proofs.
* Exact lists and tuples, local zip and zero-based enumerate, exact ranges, contiguous read-only native `q` and `B` memoryviews backed by exact bytes, and verified exact dictionary keys/values views on CPython 3.12 are the supported domains for specific forms. The single-column guard accepts 512 through 262,144 elements. No arbitrary iterator is sampled or rewound. Mutable exporters, released views and noncontiguous views decline. Views on later dictionary ABIs require separate verification.
* The private provider moved to v3. No public API changed. Set, range and direct binary matchers keep precedence. Common squared differences and simple binary expressions avoid importing the full polynomial machinery.

In a separate seven-block 3.12 diagnostic with preparation included, 16,384-element square sums took 606→120 µs on lists, 653→175 on keys, 646→171 on values, 773→19 on a contiguous signed buffer and 688→1.04 on a range. Enumerated products took 868→143 µs. A 2,048 by 128 projected dictionary batch took 18,078→45 µs. Each candidate measurement recorded all eight expected warm hits. These experiments justify the representation research only. The zip cases have the strongest upstream evidence.

### Wide inputs

The offline experiment decoded local Ethereum transfer-shaped ABI payloads and separately tested signed and unsigned vectors. No RPC or signing change was involved. The existing bridge accepted 60-bit amounts and declined 67- and 191-bit values. For magnitudes below 2^B and n rows, a conservative signed square-sum width is 2B + ceil(log2 n) + 1. At 1,024 rows, u128, u256 and u512 need up to 267, 523 and 1,035 bits respectively by this bound. Selecting a type by input width alone is unsafe.

The diagnostic decomposes signed values into signed base-2^62 columns. Existing square sums supply the diagonal and twice the existing weighted dot supplies each cross term, shifted by the sum of the column offsets. All nine reconstructions matched CPython, including i128, i256 and a signed 769-bit case. For u256, median stock time was 149 µs, preparation 556 µs and the combined reconstruction 813 µs. Even preparation exceeded stock across all nine cases. This rejects the measured Python decomposition. A fused native wide implementation remains unmeasured. No reason emerged to substitute cryptographic primitives.

## Independent repairs

**VM correctness should ship separately.** Commit `d164620` repairs floating floor division. The previous zero branch added a signed zero to the provisional quotient, losing the negative sign when the quotient was positive zero. The VM now restores the sign directly from the division and follows CPython's rounding correction when the provisional quotient lies more than half a unit above its floor. Tests force compiler-free execution, assert 100 quotient VM hits per interpreter, compare float hex representations and check zero division, comparison and conversion exceptions. The inputs include signed zeros, infinities, NaN, subnormals and a rounding boundary.

**Admission changes merit separate review.** The common path skips symbolic imports, generator creation skips repeated screening with diagnostics off, and attached tiny batches can go directly to CPython. Membership admission can decline before allocating an index when up to 64 evenly spaced probes all match one of four leading rows. Only pointer identity or exact signed integer extraction is used. The estimate never calls Python equality and never supplies an answer. A four-probe pilot missed a skewed case. This bound is a heuristic and correlated inputs can still mislead it.

| Median | CPython 3.12 baseline → candidate | CPython 3.14 baseline → candidate |
|---|---:|---:|
| First squared error 1,024 × 512, ms | 2.38 → 1.37 | 2.24 → 1.52 |
| Warm squared error, µs | 22.52 → 22.19 | 23.50 → 21.65 |
| Declined 4 × 3 generator, ns | 1,242 → 1,148 | 1,242 → 1,121 |
| Previously attached 4 × 3 generator, ns | 1,227 → 1,078 | 1,237 → 1,112 |
| Empty declined generator, ns | 126 → 126 | 128 → 124 |
| Unsupported formatting, ns | 106 → 102 | 105 → 108 |
| Unsupported dictionary lookup, ns | 50 → 51 | 46 → 48 |
| Unsupported generator, ns | 1,358 → 1,279 | 1,038 → 1,049 |

Stock declined 4 × 3 medians were 1,102 and 1,060 ns. Empty calls still cost about 32–33 ns above stock. In the separate 3.12 early-match probe, semi-membership took 15.87→15.93 µs and anti-membership 5.39→7.97 µs from stock to candidate. The remaining anti-membership cost and cold single-sum regressions argue for further cost tuning. No universal overhead improvement is claimed.

## Qualification

All timings below use stock and precompiled execution, without a Zig JIT campaign. The table covers complete process medians in milliseconds for seven blocks of the existing panel. Its hand-written Zig comparison has a narrower input domain and uses prepacked columns, as detailed in the original report. Four eligible shapes per case each require one first and two warm hits per block. The 4 × 3 controls require zero. CPython 3.11 lacks the inlined comprehension route and runs the two supported loop cases.

| CPython | Cases | Stock | ed85fb7 | Candidate | Manual Python | Reference Zig | Candidate hits | Tests passed / skipped |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 3.11.18 | 2 | 387.9 | 49.1 | 47.5 | 42.9 | 39.7 | 168/168 | 101 / 82 |
| 3.12.14 | 17 | 3044.0 | 122.8 | 120.6 | 146.8 | 140.4 | 1428/1428 | 183 / 0 |
| 3.13.18 | 17 | 2572.5 | 127.3 | 123.3 | 148.5 | 149.1 | 1428/1428 | 153 / 30 |
| 3.14.10 | 17 | 2370.4 | 132.5 | 120.1 | 142.9 | 139.6 | 1428/1428 | 154 / 29 |
| 3.15.2 | 17 | 2267.5 | 113.7 | 112.8 | 131.8 | 131.9 | 1428/1428 | 153 / 30 |

All five modes matched output hashes. The baseline missed one interval-overlap hit at n=256 on 3.14. The candidate passed all 5,880 large-call checks. The 13 targeted suites cover threshold differentials, oversized integers, missing keys, field mutation, subclasses, callbacks, builtin rebinding, tracing and child monitoring. Stock one-line generator LINE events differed by interpreter, so the test requires all 512 PY_RESUME events. See the compressed pytest logs for version-specific skips. No available-case failures were suppressed.

Other existing controls retained native execution. The 3.12 indexed aggregation process median was 2,338 ms stock, 76.23 baseline and 75.07 candidate. The full symbol, trailing-volume, dependency and notional cases respectively measured 377×, 318×, 173× and 1,095× warm against stock. The largest symbol case slowed from 61.96 to 64.37 µs against baseline. On 3.12, affine and floor at 262,144 iterations took 61.86→63.69 ns and 253.01→251.69 ns against baseline. On 3.14 they took 61.55→62.40 and 251.75→250.52 ns. Prepared stdlib set overlap took 1.365→1.343 ms and 1.410→1.414 ms respectively. These point estimates cannot rule out small regressions.

### Independent controls

The independent panel used the same 42 upstream pyperformance 1.14.0 definitions, task zero, one loop, one warmup and one value per fresh worker. All 1,176 workers completed. The original launcher verifies PID, mode and active eval calls in each accelerated subprocess. Ratios are geometric means of per-definition stock/candidate medians, with all regressions retained. The short worker protocol measures sensitivity to startup and has limited steady-state precision.

| CPython | First | Warm | Process | Worst warm |
|---|---:|---:|---:|---|
| 3.12 | 1.026× | 1.017× | 0.951× | typing_runtime_protocols 0.809× |
| 3.14 | 1.030× | 1.014× | 0.948× | hexiom 0.742× |

No synthetic math results enter these means. The independent and Ape panels compare stock to candidate. They do not isolate incremental changes against the branch baseline. Some independent and Ape blocks overlapped on separate pinned CPUs sharing a two-CPU quota, and portions of the other runs overlapped test or diagnostic activity. CPU frequency, thermal conditions and filesystem caches were uncontrolled. Small differences warrant replication on an isolated host.

### Ape lifecycle

Ape 0.8.55 on 3.12.14 used the workload-frontier project, real entry point, preinstalled Solidity compiler, local providers, synthetic accounts and deterministic script. Seven randomized blocks produced 98 successful process measurements after a sandbox pilot timed out on Foundry loopback. The eight pilot rows remain in `ape-sandbox.jsonl.gz` and are excluded from the complete rerun. Help hashes, compiled contract digests, canonical state and per-scenario gas, trace and signed bytes agreed.

| Lifecycle | Stock s | Candidate s | Median Tier 1 hits | Median Tier 3 hits |
|---|---:|---:|---:|---:|
| Help | 0.963 | 0.971 | 0 | 0 |
| Cold compile | 1.241 | 1.269 | 170 | 0 |
| Cached compile | 0.916 | 0.935 | 0 | 0 |
| Collect | 2.247 | 2.245 | 2 | 4 |
| Local tests | 3.109 | 3.180 | 2,976 | 4 |
| Foundry tests | 5.090 | 5.132 | 669 | 4 |
| Deployment, interactions, events and serialization script | 2.311 | 2.283 | 2,965 | 4 |

Process geometric mean was 0.990×. Tier 3 hit counts alone cannot establish math exposure. The lifecycle shows no attributable gain from lifted math. General object lookup, method dispatch, iterators and mutation remain priorities for conventional JIT work. For network, subprocess and native-extension costs, the first question is how much time remains in Python.

## Reproduction

Audit the checked-in results with the standard library from the repository root. Run with assertions enabled.

```bash
python3 benchmarks/competitive/lifting/verify.py
```

The [environment manifest](../../benchmarks/competitive/results/lifting/environment.txt) records versions. To collect new results use a fresh Linux checkout with uv, npm, gcc, curl, taskset and loopback access. The original [fixture setup](https://github.com/mewmix/epona/blob/6386f77ea2ea866cb7ad051c1c438807d9503ecb/benchmarks/competitive/frontier/setup.sh) includes its own cohort locks and compiler checksums. The separate benchmark checkouts are read by the harness without source edits.

```bash
export W=/tmp/wf BASE=/tmp/sl-base FRONTIER=/tmp/af-frontier
export ZIG_GLOBAL_CACHE_DIR=/tmp/zig-epona EPONA_CACHE_DIR=/tmp/epona-algebra-cache
export UV_PYTHON_INSTALL_DIR="$W/python" UV_CACHE_DIR=/tmp/uv-epona
git worktree add --detach "$BASE" ed85fb7
git worktree add --detach "$FRONTIER" 6386f77
(cd "$FRONTIER" && source benchmarks/competitive/frontier/setup.sh && bash benchmarks/competitive/ethereum/prepare.sh)
git clone https://github.com/TheAlgorithms/Python.git /tmp/sl-alg
git -C /tmp/sl-alg checkout --detach 9059f70e80e3be3c987b9e7c20d63f5053b0d440
git clone https://github.com/joelgrus/data-science-from-scratch.git /tmp/sl-ds
git -C /tmp/sl-ds checkout --detach d5d0f117f41b3ccab3b07f1ee1fa21cfcf69afa1
py=$W/c12/bin/python
uv pip install --python "$py" --target /tmp/sl-pkgs --no-deps --only-binary :all: -r benchmarks/competitive/lifting/inspected.txt
uv pip install --python "$py" --target /tmp/sl-deap --no-deps moocore==0.2.0 cffi==2.1.1 pycparser==3.12
uv pip install --python "$py" --target /tmp/sl-mpl --no-deps matplotlib==3.10.8
uv pip install --python "$py" --target /tmp/rdf --no-deps rdflib==7.4.0 pyparsing==3.3.3
for pair in 11:3.11.18 13:3.13.18 15:3.15.2; do
    envdir="$W/c${pair%:*}"
    uv venv --python "${pair#*:}" "$envdir"
    uv pip install --python "$envdir/bin/python" pytest==9.2.0 hypothesis==6.173.2 \
        packaging==26.4 pluggy==1.7.0 iniconfig==2.3.1 pygments==2.21.0 sortedcontainers==2.4.0
done
export ZIG=$(echo "$W"/c12/lib/python*/site-packages/ziglang/zig)
for v in 11 12 13 14 15; do
    for tree in "$BASE" "$PWD"; do
        (cd "$tree" && "$W/c$v/bin/python" -c 'import sysconfig; sysconfig.get_config_vars()["LDSHARED"]="gcc -shared"; from native.build_native import build_all; build_all()')
    done
done
bash benchmarks/competitive/lifting/replay.sh
```

The replay writes new measurements under `results/lifting` and keeps the original algebraic results separate. It runs panels sequentially. The historical independent campaign used CPU 0 and the concurrent Ape campaign used CPU 1. The original indexed control calls the supplied baseline `main`. Some result metadata reports the HEAD immediately before the measured working tree was committed. The runtime checkpoint is `3054506`. The replay's assembled script was syntax-checked and its component campaigns were run separately. Earlier discovery and domain measurements predate the final admission changes as recorded in the ledger.
