# Immediate mathematical specialization

The first eligible call can run a complete kernel. The original [indexed workloads](../../benchmarks/competitive/indexed_aggregation.py) took **85.60 ms per fresh process** on the measured Linux host. That is **2.12× faster than the indexed checkpoint**, **21.77× faster than main** and **28.36× faster than stock CPython**. These are medians for one fixed workload mix.

## How admission works

1. The direct C matcher retains priority, including its existing affine and floor sums. For other cold functions, the hook checks bounded bytecode and input hints before the normal loop threshold. It considers nested scans with at least 8,192 potential visits, at least 128 set pairs, or a range candidate with an exact integer argument or literal of magnitude at least 8,192. The range check estimates scale without executing the expression. An unrelated large coefficient can trigger a probe.
2. The early callback can only attach a complete mathematical plan. A miss can proceed to the ordinary hot path on later calls. Small prepared batches can grow into eligibility. The hook checks the actual aggregation cost or set pair count before calling the attached Python wrapper. The detailed set reuse estimate and exact snapshot validation remain in the existing bridges.
3. The [reduction recognizer](../../src/epona/tier3/reductions.py) uses the version-aware bytecode frontend. It identifies the reduction, domain, term and predicate, then checks a single reconstructed candidate against the entire function. CPython compiles the structural check from fixed tokens, integer literals and generated slot names. It never executes that candidate. Both instruction streams, constants, capture layouts and exception cleanup must agree when a generator is present. The check is limited to 512 bytes per code object, 16 constants, 16 locals, one nested generator and 24 instructions in a range term. Builtin binding checks decline namespaces exceeding 8,192 combined keys.
4. Exact range terms reuse the existing polynomial coefficient proof and precompiled affine, floor and degree-two or degree-three kernels. The existing indexed plans handle counts, grouped sums, range queries and separable expressions. No persistent snapshot is added.

On CPython 3.12+ the following spellings can qualify alongside explicit accumulation and inlined list comprehensions.

```python
def totals(rows, queries):
    return [sum(v for k, v in rows if k == q) for q in queries]


def counts(rows, queries):
    return [sum(1 for k in rows if q >= k) for q in queries]


def weighted(start, stop, step, scale, bias):
    return sum(scale * i + bias for i in range(start, stop, step))
```

Reversing comparison operands also reverses the range direction. The matcher accepts `total += term` and `total = total + term`, and a fresh append loop can collect inner sums. Bare `sum(range(...))` can use the affine kernel. The early explicit polynomial path accepts literal initial values from −5 through 256. Other loop shapes can still use ordinary hot admission.

Generator frames are never individually replaced. Escaping generators, external closure inputs, arbitrary calls and filtered polynomial terms are outside this proof. The hook guards tracing and watched builtin bindings. The wrappers check for collection callbacks, a near GC threshold and local monitoring on generator code. The existing exact-type checks and widened arithmetic or fallback apply, including zero strides and divisors. The matcher does not reassociate floats. These features were tested locally on CPython 3.12.14. The broader wheel matrix was not rerun.

## Indexed panel

Five randomized blocks pinned to CPU 0 on Linux x86-64, AMD EPYC 9V74, Zig 0.14.1 and GCC 14.2. Each process ran all four unchanged functions in the original order at three eligible sizes and a 4 × 3 control. The [input digest and call counts match the previous campaign](INDEXED_AGGREGATION.md). Stock, main `595ff96`, previous `72b885d` and candidate `a44b054` used the same interpreter. Both JIT and disk caching were disabled. The subsequent `6be0967` change only affects range coefficient captures.

| Median worker | Stock | Main | Previous | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Complete process, ms | 2,427.57 | 1,863.08 | 181.73 | 85.60 |
| Import and install inside worker, ms | — | 5.00 | 5.19 | 5.62 |

Process time includes startup, JSON input decoding, installation, cold admission, all calls, checks and teardown. Parent corpus extraction is excluded. Each eligible size uses two separately timed calls and 18 warm calls. First-call hit counters are sampled outside the timed calls. All digests agreed. Each native invocation pays for dispatch, validation, snapshot construction, indexing, boxing and cleanup.

| Full size | Previous first ms | Candidate first ms | Previous warm µs | Candidate warm µs |
| --- | ---: | ---: | ---: | ---: |
| Symbol frequency | 25.626 | 3.216 | 67.29 | 60.06 |
| Trailing volume | 24.616 | 0.421 | 85.59 | 79.01 |
| Dependency bytes | 6.256 | 0.325 | 32.32 | 29.15 |
| Notional cents | 32.190 | 0.282 | 41.51 | 34.11 |

First-call coverage rose from 0/20 to 20/20. Both indexed versions recorded 1,080/1,080 eligible warm hits. The first symbol call pays the lazy frontend import. Some smaller warm cases slowed, including the 261 × 261 projection from 7.98 to 9.06 µs and the 523 × 523 projection from 15.44 to 16.97 µs. The half-size symbol case moved from 25.28 to 26.14 µs. The measurements do not isolate a cause for these changes.

| Declined 4 × 3 controls, ns | Stock | Previous | Candidate |
| --- | ---: | ---: | ---: |
| Symbols | 408 | 886 | 455 |
| Windows | 579 | 1,013 | 639 |
| Dependencies | 362 | 805 | 382 |
| Projections | 717 | 1,153 | 728 |

Both indexed versions recorded zero native hits across 20,000 timed tiny calls. Candidate overhead over stock ranged from 11 to 60 ns. Seven paired runs of the existing unsupported-frame controls measured previous/candidate formatting at 128.87/123.74 ns and dictionary lookup at 71.98/71.81 ns, with zero hits. Standalone import was 0.726/0.687 ms and installation was 2.629/2.325 ms.

## Additional coverage

A separate five-block panel uses the same stdlib names and sets, the existing descending affine workload and the optimization-precedence squares fixture. It measures first and warm calls only. The panel collects garbage before each case outside timing, checks output digests and records exact hit counts. The first affine generator probe exposed a missed lexical capture order, corrected in `6be0967`. The table uses the corrected range path.

| Workload | Previous first ms | Candidate first ms | Previous warm µs | Candidate warm µs |
| --- | ---: | ---: | ---: | ---: |
| Set overlap | 35.636 | 3.257 | 1,371.67 | 1,355.82 |
| Symbol count generator | 3.173 | 1.369 | 3,097.01 | 22.34 |
| Explicit affine | 0.017 | 0.007 | 0.051 | 0.051 |
| Affine generator | 5.447 | 0.974 | 5,468.39 | 0.734 |
| Explicit squares | 4.165 | 0.262 | 0.112 | 0.114 |
| Squares generator | 4.143 | 0.273 | 4,465.86 | 1.596 |
| Squares list | 4.872 | 0.227 | 770.30 | 1.044 |

The previous version hit on 5/35 first calls, all explicit affine. The candidate hit on 35/35. Warm native coverage expanded from four to all seven functions. The generator and list wrappers pay additional guards relative to a direct loop capsule.

## Reproduction

Build each checkout with the same interpreter and toolchain. Run the indexed and coverage panels with the prior benchmark's standard library and installed metadata. The controls also require Zig for their separate compilation lifecycle check.

```sh
python benchmarks/competitive/indexed_aggregation.py --baseline-src ../epona-main/src --previous-src ../epona-indexed/src --output indexed.json
python benchmarks/competitive/immediate_coverage.py --previous-src ../epona-indexed/src --output coverage.json
python benchmarks/competitive/bitset_controls.py --baseline-src ../epona-indexed/src --repeats 7 --output controls.json
```

[Indexed samples](../../benchmarks/competitive/results/immediate.json.gz) · [Coverage samples](../../benchmarks/competitive/results/immediate-coverage.json.gz) · [Unsupported and lifecycle controls](../../benchmarks/competitive/results/immediate-controls.json.gz)
