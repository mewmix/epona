# Repeated-schema JSON decoding

This checkpoint uses `main` at `badc6e5` and the existing JSON corpus, phase profiles, and fresh-process harness. The repeated-record profile attributes 19% of decode time to container operations and 14% to string allocation, copying, and hashing. The candidate targets key construction and memo lookup while constructing ordinary Python objects in the original scanner. V8's express lane uses verified property metadata to avoid repeating key work in its encoder. Here the input is text, so every reuse requires a raw key comparison. [Committed attribution](TRANSPARENT_JSON_FEASIBILITY.md#native-phase-attribution) · [V8 express lane](https://v8.dev/blog/json-stringify)

## Structural plan and proof

At each of eight object depths, the plan retains up to 32 ordered field names, using the name-vector representation of the Tier 2 binary descriptor. A JSON-specific side array records the raw span through the closing quote. Compatible repeated spellings reuse the scanner memo's canonical Unicode object and the hash already computed by that memo. The probe uses dynamic names from the document. The declared Tier 2 validation and construction descriptors are independent of this acquisition step.

At a valid opening quote, an in-bounds byte-for-byte match through the previous closing quote proves both the decoded key and the next input position. Both spans have the same CPython Unicode representation and strictness in the same scan. Full equality is required even for equal prefixes, escaped spellings, Unicode code units, and truncated inputs. Each stock memo miss follows the original string decoder and canonicalization path. Each dictionary is constructed through the original ordered `PyDict_SetItem` operations, so duplicate keys keep their first insertion position and their last assigned value. The decoder keeps the original value parser, recursion checks, callbacks, and errors.

Raw spans and canonical names are borrowed from the active input and memo. The plan dies before the scanner clears its memo. The memo version guards the borrowed names. Watched or externally modified memos and scanner re-entry disable reuse. A constant callback disables reuse before the call. Object hooks, pairs hooks, custom integer and float parsers, string subclasses, and inputs shorter than 256 code units use stock scanning. Long fields and deeper or wider objects use the stock key path. Space is bounded independently of input size, and no values, input object identities, or key names are cached across documents.

## Incremental performance

Seven interleaved fresh-process blocks ran on Linux x86-64 with CPython 3.12.14 and GCC 14. The stock-installed Epona comparison used the `main` native build. The same-source control and candidate both used the checksum-pinned CPython source compiled by the same GCC invocation. Separate equivalent-output and scaling runs used different pinned CPUs. Timing ran on a shared host with a two-CPU quota. Process speedups include setup, first call, warm batch, and result verification. [Raw transparent samples](../../benchmarks/competitive/results/shape-transparent.json.gz) · [Paired wall and CPU intervals, cold time and RSS](../../benchmarks/competitive/results/shape-summary.json.gz)

| Workload | Warm vs current Epona | Warm vs same-source control | Process vs current Epona |
| --- | ---: | ---: | ---: |
| Django signing deserialization | 1.30× | 1.27× | 1.14× |
| Requests response deserialization | 1.45× | 1.03× | 1.03× |
| pyperformance JSON loads | 1.21× | 1.07× | 0.99× |
| Web3.py RPC deserialization | 1.07× | 1.01× | 0.98× |
| CITM catalog | 2.16× | 1.39× | 1.42× |
| Twitter corpus | 1.28× | 0.96× | 1.07× |
| Canada corpus | 1.02× | 0.95× | 1.04× |
| Repeated records | 1.43× | 1.34× | 1.24× |

The counted build observed 24,334 matching keys per CITM decode and 2,420 per Twitter decode. Canada had zero. The repeated-record fixture had 864, 89,568, and 358,368 matching keys at 28, 2,800, and 11,200 records respectively, with 32 stock key reads at each size. Candidate median wall time was 0.135, 9.243, and 45.613 ms at those sizes. Median peak RSS was within 56 KiB of current Epona in the three scaling cases. Timings use the uninstrumented build. [Scaling, cold timing, RSS and diagnostic key counts](../../benchmarks/competitive/results/shape-scaling.json.gz)

The separate equivalent-output comparison checks fully materialized ordered Python results. Median times for CITM were 5.91 ms for the shape candidate, 4.48 for orjson, 5.79 for msgspec, and 6.34 for simdjson. Equivalent-output timing applies to the pinned corpus. The earlier feasibility campaign documents API differences on duplicate keys, out-of-range numbers, invalid UTF-8, and hooks, and retains its optimized Zig native-only reference. [Equivalent-output samples](../../benchmarks/competitive/results/shape-equivalent.json.gz) · [Prior native-only Zig comparison](../../benchmarks/competitive/results/json-feasibility-zig-native.json.gz)

## Number conversion decisions

- **Eisel–Lemire** is the first numeric candidate if a second measured float-heavy workload warrants it. Cached powers and wide integer multiplication can identify the correctly rounded binary64 result. The fast path must certify the rounding interval, including truncated input and exact half-way cases, or use CPython's conversion. JSON lexeme recognition, custom parser callbacks, signed zero, overflow/subnormal handling, and arbitrary-size integers stay under the stock contract. Canada gives a measured 54% decode cost for number conversion. [Number Parsing at a Gigabyte per Second](https://doi.org/10.1002/spe.2984)
- **Schubfach and Dragonbox** generate shortest round-trip decimal digits from the representable interval. A Python formatter must additionally agree on closest candidate and tie selection, fixed/exponential cutoff, exponent spelling, trailing `.0`, negative zero, and JSON nonfinite controls. The Canada encode profile motivates numeric conversion, but this experiment exercises decoding. [Schubfach reference](https://doi.org/10.1002/spe.70056) · [Dragonbox policies](https://github.com/jk-jeon/dragonbox)
- **Champagne Gareau–Lemire and reciprocal digit extraction** target bounded integer-to-decimal conversion. Fixed-point reciprocal multiplication can replace division on a word domain. The offline proof establishes exact quotient and remainder extraction for unsigned 32-bit inputs and divisors 10, 100, and 10,000, with a 64-bit product. A signed/SIMD implementation still needs range dispatch and arbitrary-precision and digit-limit fallback. The committed phase profiles lack comparable integer-formatting exposure in unrelated applications. [SIMD integer conversion](https://arxiv.org/abs/2604.26019) · [Counterexample checks](../../benchmarks/competitive/results/shape-decimal-proof.json)

## Qualification and decision

**Accept as a research checkpoint. Defer runtime adoption.** The experiment passed 32 targeted contracts and 600 Hypothesis-generated differential examples per decoder build against stock CPython. The instrumented source builds passed the same suite under ASan and UBSan. Verification covers duplicate keys, order, key aliases within a scan and distinct identities across scans, scanner re-entry, dictionary mutation, malformed positions, custom parsers, Unicode, big integers, signed zero, and exact float boundary values. [Contract results](../../benchmarks/competitive/results/shape-contracts.json.gz) · [Sanitized results](../../benchmarks/competitive/results/shape-contracts-asan.json.gz)

CITM, Django, and repeated records show attributable gains. The identical-source control accounts for most of the Requests and Twitter gains against Epona; the shape check slightly regresses the Canada and malformed cases against that control. The source probe uses pinned private scanner and dictionary internals. Extending compiled Tier 2 schemas or replacing the packaged scanner requires broader performance and platform qualification. The Epona package uses its existing runtime, wheel build, and release gates.

## Mixed-layout follow-up

A separate variant probes a two-entry bucket only when the ordered field plan misses. Up to four raw code units choose one of 128 buckets. A quote terminates the prefix, so following whitespace and values do not affect routing. A hit requires full comparison through the original closing quote. Both plan layers use the same guarded scanner memo and document lifetime.

The counted variant avoided 6,739 additional stock key reads in Twitter and Requests, and 1,213 in Django. Seven fresh-process blocks gave Twitter 1.11× warm speedup against the same-source control with a paired interval of 1.05–1.15×. Requests was 1.05× against that control with an interval of 0.94–1.18×. Compared with the ordered shape plan, the raw-key variant was 1.15× for Requests and 1.07× for Twitter. Both intervals crossed parity. Requests complete-process time was 1.01× relative to the ordered plan, and Canada complete-process time was 0.93×. [Raw targeted samples](../../benchmarks/competitive/results/shape-raw-targeted.json.gz) · [Paired comparisons](../../benchmarks/competitive/results/shape-raw-summary.json.gz) · [Separate key counts](../../benchmarks/competitive/results/shape-raw-coverage.json.gz)

**Retain the raw-key cache as a qualified experiment. Defer runtime adoption.** It increases key reuse for mixed layouts. Its incremental application throughput and process results remain inconclusive. All five decoder builds passed 33 targeted contracts and 600 generated inputs each, including a mixed-order collision case with shared prefixes and four-byte Unicode storage. The checks also passed under ASan and UBSan, and in a clean wheel environment with an empty executable path and no Zig. Build with `--decoder` and select `shape_raw` for timing or `shape_raw_counted` for diagnostic counts. [Contracts](../../benchmarks/competitive/results/shape-raw-contracts.json.gz) · [Sanitized contracts](../../benchmarks/competitive/results/shape-raw-contracts-asan.json.gz)

## Reproduction

Use the existing [pinned source and corpus manifest](../../benchmarks/competitive/json_feasibility/inputs.json), CPython 3.12.14, and a separately built `badc6e5` Epona source or wheel. Set `EPONA_JSON_FRONTIER` to that package root, `EPONA_JSON_CORPORA` to the pinned corpora, and `EPONA_JSON_LAB` to a scratch directory. The worker disables Zig JIT and removes the toolchain from its path.

```sh
D=benchmarks/competitive/json_feasibility
python "$D/build_probe.py" "$CPYTHON_JSON_C" "$EPONA_JSON_LAB" --decoder
PYTHONPATH="$EPONA_JSON_LAB" python "$D/shape_contracts.py" --output "$WORK/contracts.json"
python "$D/bench.py" --engine stock --engine frontier --engine decode_control --engine shape \
  --samples 7 --case pyperf-load --case requests-load --case django-load \
  --case web3-load --case load-twitter --case load-citm_catalog --case load-canada \
  --case load-repeated --case load-unicode --case load-api --case malformed --case hooks \
  --output "$WORK/transparent.json"
python "$D/summarize.py" "$WORK/transparent.json" "$WORK/summary.json" \
  --candidate shape --reference stock --reference frontier --reference decode_control
```

Use `--decoder --sanitize` in a separate build directory for ASan and UBSan, with GCC's ASan library preloaded, `PYTHONMALLOC=malloc`, and leak reporting disabled for the host interpreter. Use `shape_counted` for separate coverage measurements. `decimal_proof.py` needs `z3-solver` only when verifying the constants offline.
