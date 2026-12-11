# SIMD string scanning

The committed JSON profile separated string scanning from copying, hashing and allocation. This checkpoint tests whether SIMD can recover the scan cost while retaining the pinned CPython parser and its ordinary Python objects. It reuses the existing JSON corpus, application fixtures, and repeated-schema decoder. The identical-source control is essential because the locally compiled scanner has different code generation from the interpreter's shipped extension. [Original phase attribution](TRANSPARENT_JSON_FEASIBILITY.md#native-phase-attribution)

## Mechanism and equivalence

The shared Zig classifier computes the first code unit in a compile-time byte set, optionally including control codes below 32. It compares 8-, 16- or 32-bit code units and combines matches into a lane mask. On little-endian targets the least significant set bit gives the earliest matching lane. A zero mask proves the whole block can be skipped. The scalar tail and scalar implementation apply the same predicate. All vector loads stay inside the supplied span.

The research scanner keeps the first 16 code units of each string segment in the original scalar loop. It uses the classifier only if that prefix finds no stop. The eligible stop is exactly the first quote, backslash or, in strict mode, control code. The CPython scanner still handles the stop, Unicode construction, escapes, callbacks, and errors. In particular an invalid control character before a backslash retains its original exception position. The classifier uses constant stack space and retains no input references. The research extension dispatches to the separately compiled AVX2 object when the CPU supports it and at least one AVX2 block remains. The baseline build uses NEON on AArch64 and SSE2 on x86-64.

The standalone Zig checks exercise every first-match position across several blocks and cover wide code units whose low bytes resemble ASCII stops. Both x86-64 targets passed, as did the AArch64 test under QEMU. Disassembly confirmed AVX2 and NEON instructions. Each decoder variant passed 33 targeted contracts, 9,720 boundary and alignment cases, and 600 generated comparisons with CPython. The same suite passed with ASan and UBSan on the C bridge and Zig runtime checks enabled. [Contracts](../../benchmarks/competitive/results/simd-scan-contracts.json.gz) · [Sanitized run](../../benchmarks/competitive/results/simd-scan-contracts-sanitized.json.gz)

## Paired measurements

Seven interleaved fresh-process blocks on Linux x86-64 ran 588 workers with matching results and no errors. Wall and CPU timing, first calls, complete-process timing and peak RSS are available per worker. The speedups below use the median of the paired ratios. [Raw samples](../../benchmarks/competitive/results/simd-scan-transparent.json.gz) · [Paired intervals](../../benchmarks/competitive/results/simd-scan-summary.json.gz)

| Workload | Warm vs identical-source control | Warm vs current Epona | Process vs identical-source control |
| --- | ---: | ---: | ---: |
| Requests deserialization | 0.98× | 1.29× | 1.02× |
| Django signing deserialization | 1.06× | 1.08× | 1.00× |
| Web3.py RPC deserialization | 0.95× | 0.99× | 0.99× |
| pyperformance JSON loads | 1.13× | 1.13× | 0.99× |
| Twitter | 0.95× | 1.43× | 1.00× |
| CITM catalog | 0.97× | 1.58× | 1.00× |
| Canada | 1.03× | 1.00× | 1.02× |
| Repeated records | 1.06× | 0.99× | 1.02× |
| Long-string diagnostic | 2.25× | 4.40× | 1.20× |

The 12-case JSON median was 1.00× against the identical-source control. With the mixed-layout decoder as the control, the median was also 1.00×. The long-string fixture improved by 2.32× against that decoder, and repeated records fell to 0.95×. AVX2 improved the long-string fixture by 1.37× over baseline SIMD. [Combined decoder intervals](../../benchmarks/competitive/results/simd-scan-shape-summary.json.gz)

The instrumented path skipped about 363,000 code units per long-string input. Twitter and Requests each skipped about 100,000. CITM skipped about 10,000 across 1,307 spans, and Web3.py never entered the classifier. On the existing 28-, 2,800-, and 11,200-record inputs, the dispatched path took 0.117, 13.24, and 61.56 ms, compared with 0.137, 12.89, and 61.17 ms for the control. The largest input used about 59.3 MiB peak process RSS in both builds. Separate `tracemalloc` runs showed identical Python allocation peaks on all four checked inputs and a difference of at most one live block. These traces measure live Python allocations. [Coverage counts](../../benchmarks/competitive/results/simd-scan-coverage.json.gz) · [Scaling](../../benchmarks/competitive/results/simd-scan-scaling.json.gz) · [Allocation traces](../../benchmarks/competitive/results/simd-scan-allocations.json.gz)

## Fully materialized alternatives

Five separate fresh-process blocks compared library APIs on the same four documents. The harness checked complete result digests. Times are median warm milliseconds per fully materialized Python result. [Library API comparison](../../benchmarks/competitive/results/simd-scan-equivalent.json.gz)

| Input | Current Epona | Epona decimal opt-in | SIMD probe | fastsimdjson 2.2.0 | orjson | msgspec | pysimdjson recursive |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Twitter | 3.872 | 4.150 | 2.798 | 1.017 | 1.600 | 1.833 | 2.642 |
| CITM catalog | 11.627 | 9.974 | 7.456 | 2.263 | 4.104 | 5.021 | 5.851 |
| Canada | 35.379 | 21.404 | 34.755 | 6.983 | 9.445 | 10.490 | 10.043 |
| Long string | 1.249 | 1.290 | 0.304 | 0.106 | 0.195 | 0.184 | 0.128 |

## Decision

Keep the classifier and results in research. The long-string improvement is attributable to SIMD, but the measured applications show insufficient incremental exposure for runtime adoption. fastsimdjson was 2.75–4.98× faster than the scan probe on the four fully materialized inputs. Its reader combines simdjson's structural indexing with direct Python object construction, including presized dictionaries for larger objects. The results put a bound on how much a string-scan substitution can close the gap. [simdjson structural indexer](https://github.com/simdjson/simdjson/blob/master/src/generic/stage1/json_structural_indexer.h) · [fastsimdjson materialization](https://github.com/simdjson/fastpysimdjson/blob/main/src/fastsimdjson.cpp)

SIMD quote parity, structural index compaction, UTF-8 validation and varint decoding have different cost models. A stage-one index must cover the extra traversal through less downstream work. A vector UTF-8 validator needs previous-block state, whereas this probe scans already-decoded code units. Masked VByte uses continuation-byte masks to select a shuffle for the integer boundaries. This experiment provides no timing evidence for those separate transformations and makes no claim across the independent application corpus. [simdutf AVX2 implementation](https://github.com/simdutf/simdutf/tree/master/src/haswell) · [Masked VByte](https://github.com/fast-pack/MaskedVByte)

## Reproduction

Use the pinned source and corpora from the existing [JSON feasibility instructions](TRANSPARENT_JSON_FEASIBILITY.md#reproduction), point `EPONA_JSON_FRONTIER` at the built `39d704a` checkout, and set `EPONA_JSON_LAB` to the probe output directory.

```sh
D=benchmarks/competitive/json_feasibility
python "$D/build_probe.py" "$CPYTHON_JSON_C" "$EPONA_JSON_LAB" --string-scan
PYTHONPATH="$EPONA_JSON_LAB" python "$D/shape_contracts.py" --string-scan --output "$WORK/contracts.json"
python "$D/bench.py" --samples 7 --engine stock --engine frontier --engine decode_control \
  --engine scan_baseline --engine scan_dispatched --engine shape_raw --engine scan_shape \
  --case pyperf-load --case requests-load --case django-load --case web3-load \
  --case load-twitter --case load-citm_catalog --case load-canada --case load-unicode \
  --case load-repeated --case load-long-string --case malformed --case hooks \
  --output "$WORK/transparent.json"
```

Use `scan_counted` for coverage in a separate run. The alternative comparison uses `--contract equivalent` with `--engine fastsimdjson` and the same input fixtures. For a checked build, add `--sanitize` to the probe build, preload GCC's ASan library, and set `PYTHONMALLOC=malloc`, `ASAN_OPTIONS=detect_leaks=0` and `UBSAN_OPTIONS=halt_on_error=1` for the differential run.
