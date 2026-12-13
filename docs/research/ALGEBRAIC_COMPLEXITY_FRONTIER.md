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

The [existing aggregation matcher](../../src/epona/tier3/aggregation.py) originally interpreted at most 24 normalized term instructions over the integer basis `(1, v, q, v², vq, q²)`. Each stack entry carries its six coefficients and a structural witness. Loads introduce basis vectors, addition and subtraction act componentwise and multiplication convolves degrees. Squaring uses the same multiplication proof. A degree above two or a coefficient outside signed 64 bits at any operation declines the plan. Arithmetic cancellation back to a simple sum or product selects the original cheaper kernel.

For coefficients (a, b, c, d, e, f), define S = Σv and T = Σv². Distributivity over integers gives

```text
Σᵥ (a + bv + cq + dv² + evq + fq²)
    = (na + bS + dT) + (nc + eS)q + nfq².
```

For the example, both the squared difference and its expanded spelling yield (0, 0, 0, 1, −2, 1). The result is T − 2Sq + nq². The Zig projection reuses SIMD for S, skips T when d is zero and evaluates the remaining polynomial once per query. An explicit nested reduction into a single total accumulates those projections without allocating a list. The algorithm performs O(n + m) arithmetic after bounded recognition, using the existing O(n + m) invocation-local snapshot. The list path preserves order and duplicate queries.

The full caller and optional generator must match the reconstructed function including control flow, locals, captures and cleanup. No Python code from the witness executes. Only verified zero-seeded sums over two exact lists or tuples of exact signed 64-bit integers qualify. Variable exponents, division, arbitrary calls, mutation and filtered quadratic sums were outside this initial proof. Empty, small or oversized domains follow the existing cost guards. Current inputs are validated again before arithmetic. A late miss lets CPython run the original function, including callbacks and exceptions. No result depends on a prior invocation.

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

## Checkpoints 4–8 — bounded moment selection

The answer is yes for a restricted class. The [expression interpreter](../../src/epona/tier3/moments.py) partitions the integer line z = v − q and computes one polynomial per piece. The [Tier 3 descriptor](../../src/epona/tier3/ir.py) records the projections, inclusive cuts, grouping and weight roles. Its nonzero columns identify which of mass, first and second moment the polynomial needs. The [selector](../../src/epona/tier3/aggregation.py) preserves the existing product and add shortcuts and lowers the other projections through the same snapshot bridge. Only the final packed descriptor reaches [Zig](../../native/aggregation.zig). No runtime computer algebra system is involved.

The expression budget is now 32 normalized instructions, degree two, three pieces and two independent coordinates. A constant, v or q is a single piece. Adding or multiplying two expressions refines their existing partitions and performs the same coefficient arithmetic on each intersection. To select a minimum or maximum, require the difference to be s·z + b within the current piece. If s is zero, its sign is constant. Otherwise split at floor(−b/s) and select by the sign of s. Either value is valid at equality. Absolute value uses max(p, −p). Adjacent equal polynomials coalesce. A strict integer boundary v < q becomes z ≤ −1. A false filter contributes the zero polynomial. A repeated cut encodes an empty middle piece. The witness is compiled solely for comparison, including the generator, captured variables, control flow and exception table.

### Why the substitutions work

* **Partitions.** Sort rows by value. Differences of two prefix triples give exact statistics for any contiguous piece. A query uses binary search on widened q + cut. For absolute distance with k values ≤ q, the lower sum is kq − Sₖ and the upper sum is Sₙ − Sₖ − (n−k)q. Positive squared excess uses T − 2qS + q²N on the upper piece alone. Minimum uses S on the lower piece and qN above. Clipping gives constant tails and a linear middle. The tested conditional and filtered squares use the same proof. Work is O(n log n + m log n) with linear storage.
* **Weights and coordinates.** Set N = Σw, S = Σwv and T = Σwv². The original projection follows by distributing w, including negative weights. A zip uses exactly the shorter consumed length. Weighted absolute distance uses sorted weighted prefixes. In two coordinates add two projections. Squared norm expands to Σ‖v‖² − 2q·Σv + n‖q‖². Dot products need only the two first moments. This covers products of centered terms, without a covariance division or floating reassociation. Unpartitioned work is O(n+m) for fixed dimension.
* **Order.** Sorted element i occurs positively i times and negatively n−1−i times in the unordered absolute sum, giving coefficient 2i+1−n. Duplicates contribute zero pair difference. Inversions require original positions. A Fenwick tree counts previously seen values ≤ the current value, subtracted from the preceding position count. Each pair i < j is considered once, with no self pairs. Both algorithms cost O(n log n). Independent ordered domains retain all multiplicities. Existing strict and inclusive threshold counts use the corresponding binary search boundary.
* **Closed intervals.** For a ≤ b and lo ≤ hi, every interval ending before lo started by hi. Subtract the prefix weight of b < lo from that of a ≤ hi. Unit weights count overlaps. Reversed intervals decline. Work is O((n+m) log n) for nonempty inputs.
* **Joins.** Group rows by a validated exact equality key. A probe evaluates its group's projection, using zero moments on absence. Each duplicate row contributes once to the statistics and each duplicate probe evaluates again in order. Semi and anti counts test whether the group's unit mass is nonzero or zero. They preserve probe multiplicity without constructing a joined collection. Expected work is O(n+m) for bounded-cost keys, plus byte hashing and comparison for variable-length strings. Collision and allocation failures can decline.

The rank and endpoint algorithms need their own order statistics. They reuse snapshot, sorting, indexing and boxing. They are not derived solely by polynomial convolution. Loop shape, weight placement, tuple unpacking and predicate recognition still constrain admission. Arbitrary dimension, cross-coordinate terms, multiple independent thresholds in a polynomial filter, unrestricted dominance queries, observable joined objects and arbitrary user-defined comparisons remain deferred. The existing two-bound window kernel continues to handle sums and counts.

### Exactness and limits

Only complete verified functions over exact lists and tuples qualify. Numeric columns require exact signed 64-bit ints. Equality keys may also be homogeneous exact bytes or str. Guards watch builtin dependencies in both code objects, including sum, zip, abs, min and max. Validation repeats each invocation, with no retained item addresses. Empty, malformed, oversized or unprofitable inputs and pending collection, tracing or monitoring take the Python route. The one-domain triangular plans use the same domain twice and cap length at 131072. For zip the cost screen also bounds the original value column. Unconsumed tails have no arithmetic effect.

With n+m ≤ 2¹⁸, intermediate threshold additions and rank coefficients fit i128. Prefix weight sums have magnitude at most 2⁸¹. A weighted v² moment is bounded by 2²⁰⁷. The signed 256-bit projection bound is conservative even if all 18 expanded terms contribute on every pair. Weighted coefficients have magnitude ≤ 2²², giving 18 × 2^(22+189+34) < 2²⁵⁰. Unweighted terms use coefficients of magnitude ≤ 2⁶³ and total less than 18 × 2²²³. The native bridge also checks the weighted bound independently. Rank sums are below 2¹⁰⁰ in magnitude. The algorithms do not reorder floating operations. Integer arithmetic beyond the input or coefficient envelope falls back to the original function.

The cost screen charges preparation, materialization and estimated scan work before dispatch. It estimates sorting by bit length and discounts membership scans for early exits. It uses the combined cardinality limit as a memory bound. It does not predict arbitrary key skew or estimate exact peak allocator cost. Scalar plans still pay conservative per-query preparation estimates.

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

## Checkpoint 10 — qualification and decision

**Retain as research.** The shared representation eliminates whole inner scans on verified integer functions. Independent application exposure failed. The performance numbers below measure deliberately eligible synthetic functions. They cannot establish a speedup for the upstream workloads above.

### Complete processes and first calls

The interleaved panel uses seven fresh-process blocks per version, pinned to CPU 0. Times are median milliseconds. Base is 5a7cc1e. Candidate is 9713427 with the automatic precompiled path and no disk cache. Python and Zig are independent manual implementations. Each process includes interpreter startup, fixture generation, all case sizes and repetitions, verification and shutdown. Stock and candidate RSS are median high-water marks in KiB. The final column is a separate seven-process candidate-only recheck after simplifying plan construction and compacting the older plain snapshots. Speedups use only interleaved rows.

CPython 3.11 ran just the two triangular loops. Its generator and inlined-comprehension admission is unavailable. The other versions ran 17 cases each. The 3.11 process result misses 10× and the manual implementations are faster there.

| CPython | Stock | Base | Candidate | Python | Zig | Stock / candidate | Stock KiB | Candidate KiB | Recheck |
|---|---|---|---|---|---|---|---|---|---|
| 3.11.18 | 401.7 | 200.14 | 50.88 | 43.29 | 39.85 | 7.9× | 18388 | 20416 | 46.05 |
| 3.12.14 | 3013.62 | 2937.61 | 125.44 | 152.02 | 142.49 | 24.0× | 12032 | 14732 | 119.38 |
| 3.13.18 | 2625.34 | 2424.56 | 129.09 | 151.2 | 147.38 | 20.3× | 21976 | 25244 | 121.63 |
| 3.14.10 | 2363.59 | 2310.48 | 122.32 | 147.12 | 143.37 | 19.3× | 16628 | 20556 | 117.69 |
| 3.15.2 | 2396.5 | 2272.06 | 119.89 | 132.52 | 134.38 | 20.0× | 26660 | 30572 | 113.6 |

The table below shows CPython 3.12 warm medians in microseconds and the candidate's first call for 1,024 rows and 512 probes. The first case includes lazy frontend import. Later cases share the frontend but each specializes a fresh function. First-call absolute distance was 5.73 ms and fell to 3.43 ms in the final separate recheck. The last four columns give stock divided by candidate warm time for the full case, 512 × 256 with 90% zero injection, 64 × 64 and 4 × 3. Triangular cases only use n. Tiny calls were all declined. At 64² the triangular and membership plans still declined while the other trained plans ran natively. The sizes bracket crossover for these fixtures and do not establish an optimal threshold.

| Case | Stock | Base | Candidate | Python | Zig | First | Full | Skew | 64² | Tiny |
|---|---|---|---|---|---|---|---|---|---|---|
| absolute | 23179.7 | 24015.9 | 135.5 | 452.3 | 124.5 | 5734.3 | 171.1× | 124.3× | 15.3× | 0.9× |
| hinge | 59191.5 | 61708.3 | 111.9 | 463.7 | 125.1 | 557.1 | 529.0× | 355.6× | 47.5× | 0.9× |
| minimum | 44911.4 | 45878.7 | 105.4 | 418.8 | 127.4 | 473.6 | 426.0× | 268.0× | 33.8× | 0.8× |
| clipped | 77885.6 | 79858.7 | 117.9 | 592.0 | 236.9 | 545.6 | 660.6× | 469.2× | 64.3× | 0.9× |
| conditional | 20677.6 | 21489.4 | 108.0 | 429.5 | 118.8 | 503.2 | 191.5× | 105.9× | 16.7× | 0.8× |
| filtered | 15426.3 | 15946.4 | 115.9 | 449.5 | 127.0 | 478.6 | 133.1× | 43.3× | 12.0× | 0.9× |
| weighted | 47358.5 | 48852.5 | 30.7 | 182.4 | 119.0 | 443.8 | 1544.1× | 476.7× | 92.9× | 0.9× |
| weighted_abs | 34506.7 | 35759.8 | 122.4 | 460.9 | 128.5 | 531.0 | 282.0× | 148.4× | 25.0× | 0.9× |
| vector | 63836.6 | 63407.3 | 40.9 | 249.4 | 132.2 | 470.4 | 1561.5× | 519.0× | 99.7× | 0.9× |
| bilinear | 39425.9 | 39742.1 | 36.6 | 98.2 | 138.4 | 426.6 | 1076.9× | 301.1× | 63.1× | 0.9× |
| pair_distance | 30684.8 | 8383.4 | 38.2 | 135.0 | 4.3 | 374.2 | 804.3× | 572.3× | 1.0× | 0.9× |
| inversions | 19853.1 | 8059.8 | 61.0 | 576.2 | 11.3 | 425.1 | 325.6× | 199.1× | 0.9× | 1.0× |
| overlaps | 21261.9 | 21715.7 | 114.5 | 309.4 | 200.5 | 550.3 | 185.6× | 220.7× | 28.5× | 0.9× |
| weighted_overlap | 23380.8 | 24344.9 | 122.0 | 901.9 | 195.7 | 596.6 | 191.6× | 211.6× | 26.0× | 0.8× |
| grouped_square | 8798.6 | 9177.7 | 66.6 | 296.3 | 117.6 | 565.4 | 132.1× | 231.0× | 11.4× | 0.8× |
| semi | 650.2 | 807.1 | 28.9 | 35.7 | 111.1 | 282.0 | 22.5× | 6.4× | 1.0× | 0.8× |
| anti | 651.5 | 761.3 | 28.0 | 31.3 | 110.9 | 279.1 | 23.2× | 5.8× | 1.0× | 0.8× |

Inputs use a fixed random seed and signed-byte support. Python references use sorted prefixes, exact formulas, dictionaries, sets and compressed ranks. Zig 0.14.1 uses a separate dense histogram and Fenwick tree for that bounded input domain. Its i64 results are safe at the selected fixture sizes. Its call timer includes ctypes dispatch and copying results into Python, while column packing is in the process timer. It receives prepacked columns and uses a narrower domain than the automatic route. The Zig reference is especially effective for the two order statistics. All five implementations' output hashes agreed for all sizes. The harness reports process RSS including Python and fixtures, with no per-kernel allocator attribution.

Holding 512 probes fixed and increasing rows from 256 to 1,024 took absolute distance from 71.36 to 135.50 µs. Holding 1,024 rows fixed and increasing probes from 128 to 512 took it from 56.74 to 135.50 µs. The corresponding stock times were 5.28 and 5.63 ms rising to 23.18 ms. For weighted squared error the two starting times were 18.88 and 21.73 µs rising to 30.67 µs. For grouped squared error they were 39.55 and 39.16 µs rising to 66.60 µs.

Each full version achieved 1,428/1,428 expected hits on runs with n ≥ 256. CPython 3.11 achieved 168/168. The separate recheck matched these totals. The attribution diagnostic required one first-call hit and an aggregation compilation record for each eligible function. In a separate 100-call diagnostic with every probe matching the first item, CPython 3.12 semi counts took 13.71 µs stock and 19.27 µs indexed. Anti counts took 5.35 and 18.94 µs respectively. These are single-process negative controls. Short-circuit membership is particularly sensitive to input distribution. Defer general admission pending a better profitability test.

### Existing kernels and tiny declines

The first seven-block control identified a 5–7% large warm squared-error penalty relative to 5a7cc1e. The final plain factor and quadratic snapshot stores just n+m integers and bypasses row and weight decoding. The plan uses slots to avoid loading typing solely for the plan. A nine-block repeat with the existing identifier-length fixture gave the following warm microseconds on 1,024 × 512.

| Control | 3.12 base | 3.12 final | 3.14 base | 3.14 final |
|---|---:|---:|---:|---:|
| Squared error | 22.48 | 22.59 | 21.71 | 21.78 |
| Scalar spread | 19.07 | 16.53 | 17.31 | 16.56 |
| Product | 17.50 | 17.50 | 17.35 | 16.30 |

All expected control hits passed. Warm time was preserved within the resolution of the test. Cold squared error **regressed** from 1.47 to 2.37 ms on 3.12 and from 1.68 to 1.86 ms on 3.14. The frontend now loads the IR and moment arithmetic on admission. Import timing showed those extra imports, though it does not isolate the entire change. Control process medians were 70.18 to 75.58 ms and 69.13 to 68.24 ms respectively. The cold regression remains open.

The ordinary 4 × 3 squared-error control cost 1.416 versus 1.096 µs stock on 3.12 and 1.300 versus 1.055 µs on 3.14. A second experiment varied probe count and disabled Tier 3. On 3.14 the trained generator at three probes took 1.065 µs stock, 1.048 µs with Tier 3 off, 1.250 µs base and 1.333 µs final. The equivalent inlined list took 0.669, 0.692, 0.709 and 0.742 µs. The trained generator at zero probes added 47 ns over stock and at eight probes added 443 ns. Even before training the three-probe generator cost 1.245 µs, with zero recorded guard failures. After training it had one cost-guard decline per call and zero native hits. The wrapper-bypass test confirms that the native size check avoids Python snapshot dispatch. This points to a combination of fixed dispatch and generator-related overhead. Exact cost attribution inside CPython remains open.

### Verification and reproduction

Linux 6.18.64 x86-64, AMD EPYC 9V74, two-CPU quota, 8 GiB cgroup, GCC 14.2.0, Zig 0.14.1, regular GIL builds. CPU frequency and filesystem caches were uncontrolled. Some diagnostics and tests ran on a separate logical CPU during measurements. Treat small differences cautiously. Timings include per-call validation, allocation, indexing and boxing. The main panel uses two warm calls on large inputs, 25 on 64² and 500 on tiny inputs. No results were dropped.

The twelve-suite test pass counts on 3.11 through 3.15 were 100, 173, 143, 144 and 143. Skips were 73, 0, 30, 29 and 30, including version-specific regions and missing NetworkX in the minimal environments. Another 55 checks passed on 3.12 with one missing Ethereum dependency. All five Ethereum kernel tests passed in the Ape environment. An initial run without Zig visible on 3.11, 3.13 and 3.15 encountered a signed-zero VM error and a JIT-tier expectation failure. Both reproduced on 5a7cc1e on 3.11 and passed with the pinned compiler on all three. The independent no-Zig floating VM issue remains unresolved.

The matrix covers signed extremes, cancellation, negative weights, duplicates, empty and malformed inputs, mixed types, huge Python integers, subclasses, callback ordering, mutation between calls, builtin rebinding, local generator monitoring and tracing. The offline check uses SymPy 1.14.0 only for identity validation. Tests used pytest 9.2.0 and Hypothesis 6.173.2 in the added environments. Use exact versions in the table above and the existing workload-frontier c12 and c14 locks. Supply an absolute Zig executable path. Build the hook once per interpreter and tree as in the earlier build instructions.

```bash
export W=/tmp/wf BASE=/tmp/af-base ZIG_GLOBAL_CACHE_DIR=/tmp/zig-epona
export EPONA_CACHE_DIR=/tmp/epona-algebra-cache PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export ZIG=$(echo "$W"/c12/lib/python*/site-packages/ziglang/zig)
git worktree add --detach "$BASE" 5a7cc1e
b=benchmarks/competitive
mkdir -p "$b/results/algebraic"
"$ZIG" build-lib -dynamic -O ReleaseFast "$b/algebraic_reference.zig" -femit-bin=/tmp/algebraic.so
"$W/c12/bin/python" "$b/verify_moments.py"
for v in 11 12 13 14 15; do
    py="$W/c$v/bin/python"
    for tree in "$BASE" "$PWD"; do
        (cd "$tree" && "$py" -c 'import sysconfig; sysconfig.get_config_vars()["LDSHARED"]="gcc -shared"; from native.build_native import build_all; build_all()')
    done
    PYTHONPATH=src "$py" -m pytest -q -o addopts='' -rs tests/test_{aggregation,admission,affine_range_sum,affine_floor_sum,ir_vm_and_math,set_algebra,semantics_guards,eval_hook,guarded_lookup,unboxed_regions,prepared_integration,scalar_evolution_integration}.py
    "$py" "$b/algebraic_qualification.py" 7
    "$py" "$b/algebraic_qualification.py" confirm
    PYTHONPATH=src "$py" "$b/algebraic_qualification.py" attribution
done
for v in 12 14; do
    py="$W/c$v/bin/python"
    "$py" "$b/indexed_aggregation.py" --moments --baseline-src "$BASE/src" --blocks 9 --output "/tmp/control-$v.json"
    "$py" "$b/algebraic_tiny.py"
done
python3 "$b/algebraic_report.py"
```

[Raw evidence](../../benchmarks/competitive/results/algebraic/) includes interleaved panels, rechecks, attribution, exposure, original and repeated kernel controls, and tiny diagnostics. In the existing control harness the mode named `main` refers to the supplied baseline checkout at 5a7cc1e. The original panel and initial control used the checkpoint 9 implementation. For historical reproduction use that checkout's runtime with this benchmark harness. Running the entire sequence on the final checkout measures the final build throughout.
