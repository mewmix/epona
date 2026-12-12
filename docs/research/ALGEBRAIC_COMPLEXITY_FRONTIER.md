# Algebraic complexity frontier

Automatically recover higher-level mathematical structure from ordinary Python bytecode and replace expensive computations with provably equivalent, lower-complexity algorithms.

## Admission standard

1. Recover the iteration domains, reduction and pure expression from the existing Tier 3 frontend. Require a complete region and verify the original control flow, bindings and capture slots.
2. State the algebraic identity and the Python conditions under which it holds. Bound every native intermediate. Reject unsupported values before any observable work.
3. Use the existing cost screen and native backends. Count validation, preparation, output materialization and cold dispatch as work. Retain faster complete substitutions.
4. Compare unchanged Python functions against stock and the previous implementation. Check actual native execution, scaling, small controls, exceptions and mutation between invocations.

## First admission finding

CPython 3.14 can store the generator code for an immediately consumed sum in constant slot zero. The prior screen and verifier assumed slot one. Both now allow either location, retaining the single-child limit, complete bytecode verification and local monitoring check. The three previously failing first-call tests on 3.14.10 now reach the precompiled kernels.

## First transformation — pairwise polynomial sums

Given n inner values and m outer queries, a squared-error projection usually visits n × m pairs.

```python
def scores(values, centers):
    return [sum((v - q) ** 2 for v in values) for q in centers]
```

The [existing aggregation matcher](../../src/epona/tier3/aggregation.py) interprets at most 24 normalized term instructions over the integer basis `(1, v, q, v², vq, q²)`. Each stack entry carries its six coefficients and a structural witness. Loads introduce basis vectors, addition and subtraction act componentwise and multiplication convolves degrees. Squaring uses the same multiplication proof. A degree above two or a coefficient outside signed 64 bits at any operation declines the plan. Arithmetic cancellation back to a simple sum or product selects the original cheaper kernel.

For coefficients (a, b, c, d, e, f), define S = Σv and T = Σv². Distributivity over integers gives

```text
Σᵥ (a + bv + cq + dv² + evq + fq²)
    = (na + bS + dT) + (nc + eS)q + nfq².
```

For the example, both the squared difference and its expanded spelling yield (0, 0, 0, 1, −2, 1). The result is T − 2Sq + nq². The Zig projection reuses SIMD for S, skips T when d is zero and evaluates the remaining polynomial once per query. An explicit nested reduction into a single total accumulates those projections without allocating a list. The algorithm performs O(n + m) arithmetic after bounded recognition, using the existing O(n + m) invocation-local snapshot. The list path preserves order and duplicate queries.

The full caller and optional generator must match the reconstructed function including control flow, locals, captures and cleanup. No Python code from the witness executes. Only verified zero-seeded sums over two exact lists or tuples of exact signed 64-bit integers qualify. Variable exponents, division, arbitrary calls, mutation and filtered quadratic sums are outside the proof. Empty, small or oversized domains follow the existing cost guards. Current inputs are validated again before arithmetic. A late miss lets CPython run the original function, including callbacks and exceptions. No result depends on a prior invocation.

The snapshot bounds n + m by 2¹⁸, hence nm ≤ 2³⁴. The magnitude of each input and coefficient is at most 2⁶³. Each per-item square fits signed 128 bits. The existing first moment fits signed 128 bits, and the second moment, projection and accumulated total use signed 256 bits. The absolute sum of the six expanded contributions is bounded by 6 × 2²²³, below 2²⁵⁵. The same bound covers partial Horner evaluations. Results use the existing wide Python integer boxer. Floats, booleans, subclasses and larger integers stay in Python.

## Qualification

The [indexed runner](../../benchmarks/competitive/indexed_aggregation.py) now accepts `--moments`. It uses the existing 128-file standard-library token fixture. Each observation is the length of a distinct name in one module. A seeded shuffle supplies 1,024 observations and 512 candidate centers. The two new reductions measure squared error per center and total pairwise spread. The original product workload runs on the same integers as a precedence control. These are constructed mathematical workloads using real inputs. They do not establish how often this structure occurs in applications.

Seven randomized blocks per interpreter ran stock, main `e61cf9a` and candidate `1d7744a` in fresh processes pinned to CPU 0 on Linux x86-64, AMD EPYC 9V74. Both Epona builds disabled Zig JIT and disk caching. Build tools were GCC 14.2 and Zig 0.14.1. The two interpreters have different standard library corpora. All modes within an interpreter received the same JSON input. Input digests, result hashes, individual calls and compilation records are in the raw [3.12](../../benchmarks/competitive/results/moments-c12.json.gz) and [3.14](../../benchmarks/competitive/results/moments-c14.json.gz) reports.

| CPython | Stock ms | Main ms | Candidate ms | vs stock | vs main |
|---|---:|---:|---:|---:|---:|
| 3.12.14 | 1380.22 | 851.61 | 76.73 | 17.99× | 11.20× |
| 3.14.10 | 1363.31 | 831.16 | 69.81 | 19.67× | 11.90× |

Times are medians of complete processes. Speedups are medians of paired ratios. The main-to-candidate speedup ranged from 8.76× to 11.72× on 3.12 and 10.92× to 13.70× on 3.14. Process timings include startup, JSON decoding, activation, admission, repeated snapshots, computation, boxing, verification and teardown. Extraction of the source corpus is outside timing. Each workload has two initial calls and 18 warm calls per eligible size plus a 4 × 3 control with 1,000 warm calls.

| Warm median | 256 × 128 | 512 × 256 | 1,024 × 512 |
|---|---:|---:|---:|
| 3.12 squared error, main | 1.404 ms | 5.632 ms | 22.589 ms |
| 3.12 squared error, candidate | 7.04 µs | 10.53 µs | 22.40 µs |
| 3.12 spread, main VM | 0.382 ms | 1.531 ms | 6.214 ms |
| 3.12 spread, candidate | 4.78 µs | 8.97 µs | 17.32 µs |
| 3.14 squared error, main | 1.356 ms | 5.496 ms | 21.779 ms |
| 3.14 squared error, candidate | 5.32 µs | 10.29 µs | 20.75 µs |
| 3.14 spread, main VM | 0.391 ms | 1.554 ms | 6.099 ms |
| 3.14 spread, candidate | 4.70 µs | 8.75 µs | 18.14 µs |

Main executed all 378 eligible warm scalar spread calls per interpreter in the VM. The new plan executed the same calls via moments. Doubling both dimensions roughly quadrupled VM time while projection time roughly doubled. Squared-error generator coverage rose from zero to 378/378 warm hits per interpreter. Both new reductions hit on every full-size first call. First-call squared error fell from 23.47 to 1.61 ms on 3.12 and 22.46 to 1.70 ms on 3.14. This first workload pays the lazy frontend import. The product control retained 378/378 warm hits on the original factor kernel per interpreter.

**Small-input cost.** All tiny batches recorded zero native hits. After large inputs, 4 × 3 squared error took 1.31 µs against 1.08 µs stock on 3.12, and 1.25 µs against 1.05 µs stock on 3.14. Tiny scalar spread took 0.59 µs against 0.56 µs stock and 0.35 µs main on 3.12. The cost guard routes these calls back to Python, but the hook overhead remains.

## Reproduction

Use separate checkouts for the two builds. The commands below use a Python environment with Zig 0.14.1 and pytest installed. Run once per interpreter. In a normal build environment `python -m native.build_native` uses the interpreter's configured linker. The measured host used GCC because its configured Clang was absent.

```bash
git worktree add --detach /tmp/epona-base e61cf9a
export EPONA_CACHE_DIR=/tmp/epona-algebra-cache
for tree in /tmp/epona-base "$PWD"; do
    (cd "$tree" && python -c 'import sysconfig; sysconfig.get_config_vars()["LDSHARED"]="gcc -shared"; from native.build_native import build_all; build_all()')
done
PYTHONPATH=src python -m pytest tests/test_aggregation.py tests/test_admission.py
python benchmarks/competitive/indexed_aggregation.py --moments \
    --baseline-src /tmp/epona-base/src --blocks 7 --output /tmp/moments.json
```

The tests compare independent Python executions of 64 generated terms, including negative coefficients and products of affine expressions. They also check wide results, coefficient overflow, monitoring, shadowing, mutation, empty domains, subclasses, callback order and unsupported computations. No hosted wheel campaign was run.

## Checkpoint 9 — upstream exposure gate

**Research only.** In seven randomized blocks on CPython 3.12.14, none of the candidate processes reported a Tier 3 aggregation attachment. There is no attributable acceleration here. Three panels ran in separate fresh processes per runtime per block. Complete-process medians in seconds include startup, fixture creation, imports, Epona where enabled, result checks and shutdown.

| Panel | Stock | 5a7cc1e | f53c178 |
|---|---:|---:|---:|
| Data and graphs | 1.725 | 1.839 | 1.853 |
| ABI and local EVM | 0.563 | 0.580 | 0.585 |
| Ape local deployment and interaction | 2.224 | 2.167 | 2.278 |

Per-case medians below are milliseconds for the whole indicated call batch within its panel. They exclude factory setup. Diagnostic call counts come from separate stock cProfile runs. The executed function examples show the gap between the workload and the guarded domain. They do not establish optimization opportunities by themselves.

| Case | Stock | Base | Candidate | Executed function and obstacle |
|---|---:|---:|---:|---|
| SymPy ×3 | 69.02 | 78.17 | 76.28 | FactKB.deduce_all_facts ×407 updates symbolic facts |
| NetworkX ×8 | 51.49 | 55.45 | 55.67 | Triangle generator ×17280 intersects neighbor sets |
| scikit-learn ×10 | 28.53 | 30.38 | 29.64 | check_array ×100 validates arrays |
| SciPy ×15 | 1.41 | 1.41 | 1.58 | Brent.optimize ×15 calls a floating objective |
| statistics ×5 | 7.62 | 7.57 | 7.77 | _ss ×5 already groups exact ratios in one pass |
| openpyxl ×3 | 23.68 | 23.47 | 23.88 | parse_row ×288 constructs cells from XML |
| RDFLib ×4 | 95.45 | 110.31 | 98.39 | evalAggregateJoin ×72 consumes SPARQL binding objects |
| eth-abi ×64 | 27.91 | 28.43 | 28.01 | TupleEncoder.encode ×832 serializes nested typed values |
| py-evm ×3 | 13.72 | 12.92 | 12.50 | AccountDB.persist ×6 commits state |
| eth-ape ×1 | 1772.71 | 1726.65 | 1874.13 | Ethereum.decode_logs ×49 decodes receipts and events |

The output digest of each case matched in every process, including the Ape fixture's checked final state, calldata, events and transaction success. Profiles record upstream file, line, calls, self seconds, argument count, names and loop/generator counts. The first profile filter missed RDFLib's target-directory installation. Its executed-function list was recollected separately on CPU 1 with matching output. Timed workers used CPU 0. Small timing differences without a native attachment cannot be credited to the optimizer.

Reproduce with the c12 and ape locks, home and precompiled fixture from the separate workload-frontier checkout at 6386f77. Use its existing setup and Ethereum preparation scripts and the baseline worktree built at 5a7cc1e. The parent uses the checkout's public API factories, local eth-tester scenario, and bootstrap. No upstream source changes are needed.

```bash
git worktree add --detach /tmp/af-frontier 6386f77
export W=/tmp/wf BASE=/tmp/af-base FRONTIER=/tmp/af-frontier
uv pip install --target /tmp/rdf rdflib==7.4.0 pyparsing==3.3.3
"$W/c12/bin/python" benchmarks/competitive/algebraic_exposure.py 7
```

Raw rows are in `benchmarks/competitive/results/algebraic/exposure.jsonl.gz`. Profile rows have block −1 and are excluded from all medians.
