# Transparent JSON acceleration feasibility

The experiment starts at the validated `perf/mathematical-frontier` commit `e533920`. The rejected dataflow experiment is preserved on its own branch. The JSON comparison pins unmodified pyperformance workloads, public corpora and reference source revisions. [Input manifest](../../benchmarks/competitive/json_feasibility/inputs.json)

The transparent comparison uses the standard-library entry points and existing applications with unchanged sources. The alternative API comparison requires fully materialized Python results and includes any input or output conversion. Encoding reports exact text equality separately from round-trip value, type and order equality. Parser-only measurements have a separate denominator. Nonfinite values, arbitrary integers, Unicode, duplicate keys, user hooks and errors are contract probes even when an alternative API and CPython agree on the common corpus.

The minimum recoverable share for 1.5× throughput is one third of total time, even if that work becomes free. Native attribution and corpus variation guide the selection of a single prototype. Qualification requires error and fallback parity, representative transparent throughput, and gains in two unchanged applications.

## Native phase attribution

A Linux x86-64 `SIGPROF` sampler recorded native leaf PCs during complete CPython 3.12.14 calls. The confirmed run used one CPU and about 625 samples per case. Symbols are resolved against the installed BOLT-optimized executable. Inlining leaves some parsing, reference counting and materialization inside broader buckets. The decoding samples include object destruction when results are discarded. [Initial samples](../../benchmarks/competitive/results/json-feasibility-profile-initial.json.gz) · [Confirmed samples](../../benchmarks/competitive/results/json-feasibility-profile.json.gz)

| Workload | Largest attributable portions |
| --- | --- |
| pyperformance decode | 17% string scanning and escapes, 15% string allocation/copying/hashing, 14% container operations, 12% generic allocation |
| Repeated-record decode | 19% container operations, 14% string allocation/copying/hashing, 14% generic allocation, 8% scans and escapes |
| Twitter decode | 22% scans and escapes, 20% structural dispatch with inlined work, 18% string allocation/copying/hashing |
| CITM decode | 38% structural dispatch with inlined work, 11% container operations, 9% string allocation/copying/hashing, 6% scans and escapes |
| Canada decode and encode | 54% and 75% number conversion, respectively |
| Twitter and repeated-record encode | 46% and 30% string scanning and escapes, respectively, with additional temporary string allocation and copy costs |
| pyperformance encode | 12% string scanning and escapes, 12% destruction and explicit decref, 10% generic allocation |
| Long-string diagnostic encode | 98% string scanning and escapes |

The decode costs are distributed across operations with CPython-visible semantics. A structural SIMD scan alone has limited headroom for small API responses, pyperformance, and ordinary records. Canada has a larger numeric opportunity tied to correctly rounded conversions and CPython float formatting. The experiment selects ASCII string emission in the existing encoder. It targets a substantial stage on Twitter and repeated records and can reuse the Unicode writer. Its largest possible benefit is on long escape-free spans. The compact-token, key-interning, direct decode construction and exact-number alternatives remain feasibility analyses.

## Single prototype and correctness checkpoint

The research worker substitutes a locally built copy of CPython 3.12.14's encoder. Its paired control uses the same source and compiler flags. The only candidate change scans exact printable ASCII strings for quotes and backslashes, then writes the quotes and string directly into the existing Unicode writer. Short strings use a scalar check and longer strings use a Zig SIMD mask following Epona's existing text kernel. The guard exits before modifying the writer when a string needs escaping, a custom encoder is supplied, or the writer has widened. CPython still owns traversal, number formatting, recursion, circularity checks, error handling and user callbacks. The benchmark patch uses CPython private internals and is kept in the research harness.

The original native decoder, including its default instance, stays installed in all three lab modes. Stock, source control and candidate agreed on 750 seeded encoding cases and 29 targeted contract cases. These include exact output strings, escapes, Unicode and surrogates, arbitrary integers, nonfinite values, pretty printing, circular references, callback order, repeated callbacks and exception type, message and position. The same checkpoint records contract differences for non-stdlib libraries. [Raw contract probes](../../benchmarks/competitive/results/json-feasibility-contracts.json.gz)

## Materialization and alternative codecs

The yyjson bridge exposes two measurements over the same input and native parser. Both parse and destroy the DOM. The complete variant also creates and releases Python strings, lists, dictionaries and numbers. On Twitter, median process CPU time rose from 0.40 ms to 2.91 ms per call. On Canada it rose from 2.71 ms to 10.63 ms. The wall values in this diagnostic run include host contention, so the paired CPU figures isolate the added bridge work more reliably. This difference demonstrates why parser-only numbers overstate gains available through `json.loads`. CPython already constructs Python objects directly during parsing. [Raw materialization samples](../../benchmarks/competitive/results/json-feasibility-yyjson-materialization.json.gz)

- **Structural SIMD and compact tokens.** The simdjson profile includes native DOM stage 2 alongside Python dict insertion, UTF-8 conversion and allocation. A preliminary token tape would add work to CPython's existing direct-construction decoder unless it removes more dispatch and character handling than its second traversal costs. The Python simdjson binding has no distinct native encoder that accepts a Python object. [simdjson samples](../../benchmarks/competitive/results/json-feasibility-native-simdjson.json.gz) · [Zig std.json native-only timings](../../benchmarks/competitive/results/json-feasibility-zig-native.json.gz)
- **Keys and construction.** CPython memoizes decoded object keys within a scan after creating or reading a string. Retaining that scope and insertion behavior is necessary to preserve duplicate-key handling and key identities visible in `object_pairs_hook`. The repeated-record profile gives a potential benefit from avoiding temporary key materialization. Global key interning would extend lifetimes across calls. Neither comparison justifies replacing CPython's decoder with a general DOM plus conversion pass. [CPython native profile](../../benchmarks/competitive/results/json-feasibility-profile.json.gz) · [yyjson native profile](../../benchmarks/competitive/results/json-feasibility-native-yyjson.json.gz)
- **Exact numbers.** Canada illustrates the payoff of fast floating-point conversion. msgspec's `d2d` and integer digit emission still account for much of its encode time on that case. A general implementation would need correctly rounded conversion, identical output formatting, arbitrary integer sizes and digit limits, precise builtins' exceptions, and the original lexeme for `parse_int` and `parse_float`. Alternative contract probes distinguish the common-domain timings from changed behavior on nonfinite numbers, arbitrary precision and malformed Unicode. [msgspec native profile](../../benchmarks/competitive/results/json-feasibility-native-msgspec.json.gz) · [orjson native profile](../../benchmarks/competitive/results/json-feasibility-native-orjson.json.gz) · [Contract probes](../../benchmarks/competitive/results/json-feasibility-contracts.json.gz)

The comparator batch recorded 252 samples with equivalent parsed values, types and key order for every applicable row. The compact encode path includes conversion to Python `str` for byte-producing libraries. The transparent benchmark uses original formatting and settings. Zig's measurements operate on native values and keep their own denominator. [Equivalent API samples](../../benchmarks/competitive/results/json-feasibility-equivalent.json.gz)

The full frontier unit suite passed 110 tests. The 750 generated cases and 29 targeted checks also passed against ASan- and UBSan-instrumented copies of the encoder with Zig runtime safety checks. [Verification logs](../../benchmarks/competitive/results/json-feasibility-qualification.txt)

## Decision and acceptance results

**Terminate this feasibility investigation at the research prototype.** Direct ASCII emission recovered substantial work on selected encode inputs. It missed the 1.5× representative throughput target and remained well behind the general native-library results. The production Epona source, build configuration and package dependencies are identical to the frontier checkpoint.

The confirmation uses seven randomized fresh-process blocks with one worker at a time on Linux x86-64 CPython 3.12.14. The table shows median warm wall milliseconds per workload call. The original pyperformance dump call encodes 4,001 objects. Requests prepares a complete request locally with no network I/O. Django uses its existing signing JSON serializer. Paired speedups compare timings within each block, so they can differ from the ratio of displayed medians. [Raw confirmation and throughput](../../benchmarks/competitive/results/json-feasibility-transparent-isolated.json.gz) · [Paired intervals, CPU, RSS and cold metrics](../../benchmarks/competitive/results/json-feasibility-isolated-summary.json.gz)

| Unchanged workload or diagnostic | Stock | Frontier | Source control | Candidate | Median paired speedup vs stock |
| --- | ---: | ---: | ---: | ---: | ---: |
| pyperformance `json_loads` | 0.392 | 0.402 | 0.393 | 0.414 | 0.95× |
| pyperformance `json_dumps` | 6.842 | 7.694 | 8.076 | 6.860 | 1.03× |
| Requests response JSON decode, Twitter | 4.133 | 3.793 | 3.965 | 4.036 | 1.01× |
| Requests body encode and request preparation, Twitter | 1.569 | 1.688 | 1.858 | 1.412 | 1.11× |
| Django signing serializer encode, CITM | 2.772 | 2.924 | 3.304 | 2.616 | 1.08× |
| Small API response encode | 0.0015 | 0.0016 | 0.0017 | 0.0015 | 0.97× |
| Stdlib encode, Twitter | 1.468 | 1.425 | 1.596 | 1.047 | 1.42× |
| Stdlib encode, repeated ASCII-heavy records | 9.453 | 8.810 | 9.550 | 6.050 | 1.55× |
| Stdlib encode, long-string diagnostic | 0.694 | 0.745 | 0.638 | 0.062 | 11.15× |

The two existing encoding applications showed small warm improvements over stock. Paired intervals were 1.08–1.15× for Requests and 1.03–1.09× for Django. Whole-process execution was 0.91× and 1.00× respectively. On the repeated-record fixture throughput increased from 204 to 318 MiB/s, with a 1.24× whole-process speedup. Malformed decode, callback decode and pretty-print fallback showed no material warm regression in the isolated pass. The earlier runs are retained, including a Django decode fixture setup error from encoding the source file directly as Latin-1. The corrected fixture is generated via Django's serializer. An apparent Requests decode regression in the concurrent run did not reproduce in the isolated confirmation. [Exploratory runs](../../benchmarks/competitive/results/json-feasibility-transparent.json.gz) · [Concurrent confirmation](../../benchmarks/competitive/results/json-feasibility-transparent-confirmed.json.gz)

In the equivalent compact-output batch, repeated-record encode took 5.44 ms in the candidate, 1.34 ms in orjson and 1.80 ms in msgspec. Twitter encode took 1.65 ms in the candidate, 0.42 ms in orjson and 0.63 ms in msgspec. The long-string diagnostic is the exception. At 0.43 ms it beat msgspec's 0.50 ms and remained behind orjson's 0.15 ms. Decode results likewise favored native alternatives on Twitter and Canada even after fully materializing Python values. [Equivalent comparison](../../benchmarks/competitive/results/json-feasibility-equivalent.json.gz)

The installed frontier wheel and the prebuilt 3.12 lab probe ran in a clean environment with the Zig package absent and an empty executable path. The smoke check observed native execution in an existing frontier VM loop and verified exact JSON output through the prebuilt probe. This verifies the tested Linux wheel and the lab setup. The probe depends on the pinned CPython writer internals and was never added to the Epona wheel. [Qualification log](../../benchmarks/competitive/results/json-feasibility-qualification.txt)

## Reproduction

Use the pins and checksums in the input manifest. Download the three fixtures at the pinned `simdjson-data/jsonexamples` revision into `$EPONA_JSON_CORPORA` and the CPython source into a scratch file. Use a separately built `e533920` checkout or extracted wheel as `$EPONA_JSON_FRONTIER`, and a scratch directory for `$EPONA_JSON_LAB`. On Linux x86-64 use CPython 3.12.14, GCC and Zig 0.14.1 for the probe builds. The workers disable Zig JIT and clear the executable path when running Epona. Pyperformance 1.14.0 provides the original fixtures and workload functions. The real application comparisons used Requests 2.34.2, Django 6.1.4 and Web3.py 7.16.0.

```sh
D=benchmarks/competitive/json_feasibility
python "$D/build_probe.py" "$CPYTHON_JSON_C" "$EPONA_JSON_LAB"
python "$D/bench.py" --engine stock --engine frontier --engine control --engine candidate \
  --samples 7 --case pyperf-load --case pyperf-dump --case requests-dump-twitter \
  --case django-dump --case dump-repeated --case dump-long-string --output "$WORK/transparent.json"
python "$D/summarize.py" "$WORK/transparent.json" "$WORK/summary.json"
```

For native attribution, build `sample_pc.c` with `gcc -O2 -fPIC -shared` and pass it to `profile.py --sampler`. Compile the yyjson bridge with `gcc -O3 -fPIC -shared`, the Python and yyjson include directories, and `yyjson.c` from the pinned revision. Build the Zig comparison with `zig build-exe -O ReleaseFast -mcpu=baseline -lc`. The alternative batch used orjson 3.13.0, msgspec 0.23.0, pysimdjson 8.0.0 and yyjson 0.12.0. Use `bench.py --contract equivalent` for their full Python results and `native_reference.py` for Zig's native-only results.
