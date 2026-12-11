# Guarded object lookups

The application control is `perf/guarded-region-admission` at `94026c7`. The supplied corpus is preserved byte for byte, including its historical Windows results. This checkpoint uses the supplied Babel 2.19.0 and Packaging 26.4 fixtures and pins the same library versions. [Corpus and manifest](../../benchmarks/independent/README.md)

## Accepted experimental path

`epona.install(enable_guarded_objects=True, enable_zig_jit=False)` admits a narrow object-lookup prefix on GIL-enabled CPython 3.12. The typed frontend proves a complete return path for an instance field followed by exact dictionary or tuple indexing. It can compose exact `dict.get` with a guarded sentinel test and a second field lookup. Negative `isinstance` checks refine the returned object without boxing it again. Cold, unsupported or effectful paths restart the original Python function before an effect occurs. There is no frame reconstruction or continuation protocol.

The native capsule checks exact receiver class and CPython's type version. It reuses CPython's shared-key index or a verified object-reference slot. Materialized instance dictionaries need exact string keys. The data lookup accepts exact dictionaries with string keys and bounded small tables with only exact strings and `None` for a `None` query. Tuple indices use exact compact integers. Storage is read afresh under the GIL and the original result object is returned. Type and binding changes invalidate the guards. Negative instance tests require the actual builtin, exact metatypes, and unchanged namespace versions. A bounded cache of four observed result-class addresses and type versions is populated only when the canonical `object.__class__` descriptor and normal attribute lookup prove that the class cannot be forged. [CPython 3.12 dictionary implementation](https://github.com/python/cpython/blob/v3.12.14/Objects/dictobject.c) · [CPython type lookup and versioning](https://github.com/python/cpython/blob/v3.12.14/Objects/typeobject.c) · [Correctness cases](../../tests/test_guarded_lookup.py)

## Application qualification

The unchanged Babel 2.19 fixture formats 200 currency/decimal pairs. The candidate recorded **4,504 native lookups per workload call** in `LocaleDataDict.__getitem__`, and all 13 blocks recorded 360,320 hits over 80 timed calls. The control and flag-off candidate recorded zero. Both application result hashes matched every local worker and the historical Windows records.

| Workload and build | Median first call, ms | Median warm call, ms | Median fixed-work process, ms |
| --- | ---: | ---: | ---: |
| Babel, stock CPython | 30.136 | 5.792 | 676.260 |
| Babel, `94026c7` | 30.240 | 5.851 | 686.661 |
| Babel, candidate with option off | 30.644 | 5.928 | 699.275 |
| Babel, candidate with option on | 30.855 | 5.544 | 668.052 |
| Packaging, stock CPython | 6.861 | 5.741 | 684.563 |
| Packaging, `94026c7` | 7.156 | 5.706 | 666.884 |
| Packaging, candidate with option off | 6.855 | 5.768 | 668.781 |
| Packaging, candidate with option on | 9.024 | 5.627 | 667.801 |

Babel's median paired speedup over the branch control was **1.058× warm** (95% bootstrap interval 1.016–1.071×) and **1.019× process** (1.009–1.060×). The same-source flag-off comparisons were 1.051× warm (1.032–1.075×) and 1.035× process (1.006–1.055×). Against stock the warm speedup was 1.029× (1.009–1.064×) and the process interval was 0.972–1.044×. Packaging recorded zero native hits. Its paired warm and process comparisons against `94026c7` overlapped parity, and its flag-on first-call median rose by 1.868 ms. The feature stays opt-in. Existing accelerated controls were excluded. [Final paired samples](../../benchmarks/competitive/results/guarded-object-pairs.json.gz)

A cache-hit-only pilot reached 2,636 native lookups per Babel call and slowed the warm workload. Composing the backing lookup and simplifying the single-entry dispatch raised coverage to 3,904 calls without a clear whole-process gain. Separate type counts showed the remaining 700 calls went to `NumberPattern`, `PluralRule`, `object` or `None` keys. Refining exact result classes and verifying small `None`-key tables brought coverage to 4,504 lookups and recovered the measured gain. [Pilot samples](../../benchmarks/competitive/results/guarded-object-pilots.json.gz)

The local full suite passed 178 tests. C ASan/UBSan passed 25 focused tests covering guarded receivers, bindings, operations and dispatch. A deterministic sample of 640 varying lookups matched stock result identities, exception classes and arguments, and 143 custom callbacks. The installed CPython 3.12 Linux wheel passed the compiler-free smoke test and all eight guarded-lookup tests. With Zig unavailable, it also reproduced all 4,504 Babel lookups per call.

The first hosted candidate exposed an MSVC restriction on file-scope initialization with imported Python type addresses. The corrected implementation uses direct exact-type comparisons and constructs the type list only during plan preparation. Both MSVC-target COFF syntax checks passed. The corrected revision passed all 178 local tests and still recorded 4,504 Babel native lookups per workload call. In nine additional Babel pairs the median warm and process speedups over `94026c7` were 1.074× and 1.073×, with intervals of 0.980–1.136× and 0.992–1.100×. The two captures measure the same guarded operation with different C handling of imported type addresses. [Portability repeat](../../benchmarks/competitive/results/guarded-object-portability.json.gz) · [Original hosted compiler failure](https://github.com/mewmix/epona/actions/runs/48858947621/job/150244293813)

The consolidated run at `1aee4fb` passed both Windows native/JIT suites and the unchanged Linux empirical regression gate. The hosted startup metric moved from 6.91 to 6.60 ms and the traced comprehension peak remained 624 bytes. The Windows precedence controls preserved the required native hits across 160 workers. Their default-setting geometric mean was 0.995× warm and 1.010× process versus main. These controls are separate from the independent application gain. [Hosted run](https://github.com/mewmix/epona/actions/runs/48859786399) · [Archived hosted gate inputs](../../benchmarks/competitive/results/guarded-object-hosted.json.gz)

## Remaining application boundaries

- **Packaging.** `Tokenizer.check` and `peek` still cross a regex call, and the successful `check` branch constructs and stores a token. `check` also uses a keyword-only default. The historical Windows profile attributes 4.6% of exclusive CPU to `check` and 9.0% to regex `match` calls across the entire fixture. A complete rejection path needs the original call shape and proof that an exact regex cannot match before skipping the regex call. Ordinary tokenizer bookkeeping remains on CPython.
- **NetworkX.** The supplied Jaccard worker recorded zero native hits. The historical Windows profile attributes 28.3% of exclusive CPU to `predict` and 18.3% to `common_neighbors`. The public operation returns a generator with graph lookups and mutable neighbor views. Proving a locally consumed generator would require following backend dispatch into the graph reads and preserving each yield boundary. The existing immediate integer reduction patterns remain eligible, including the non-escaping generator subset. Stateful generators and callbacks still use CPython's `send`, `throw`, `close` and finalization.
- **Pygments.** The supplied source-highlight worker recorded zero native hits. Its historical Windows profile attributes 53.6% of exclusive CPU to regex `match` and 30.1% to `get_tokens_unprocessed`. An ordered rejection plan needs a guard on the exact pattern objects and rule order, a conservative literal or character-class disproof, and invalidation after a callback or suspension. Regex matches that remain possible must go through CPython with their capture objects. Arbitrary regex replacement and resumable native lexer frames remain deferred.
- **Mathematical integration.** This checkpoint validates one object region on a real application. The available results give no new automatic admission evidence for set ratios, semiring propagation, interning, grouped accumulation, independent SIMD reductions or sliding windows. Existing qualified paths retain precedence.

## Reproduction

Build candidate and `94026c7` checkouts against the same GIL-enabled CPython 3.12 interpreter. Install `Babel==2.19.0` and `packaging==26.4`. The paired runner loads the supplied workload factory without changing the library or fixture. It randomizes fresh process order for stock, the branch control, candidate off and candidate on. Eight warmup calls precede the fixed measured work. Profiling is separate from timing.

```sh
python benchmarks/independent/paired_objects.py --case babel --case packaging \
  --baseline-src /path/to/94026c7/src --candidate-src src \
  --blocks 13 --calls 80 --cpu 1 --output object-pairs.json
```
