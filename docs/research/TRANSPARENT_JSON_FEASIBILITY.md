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
