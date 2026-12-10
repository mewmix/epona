# Archived dataflow experiment

This research did not pass the application acceptance gate. The prototype source is preserved in commit `3573d93` and branch `perf/generalized-dataflow-fusion`; production files are deliberately restored before merging. The benchmark scripts here require that historical checkout for candidate execution.

## 16. Generalized dataflow fusion experiment

**Decision.** Reject the implementation for application deployment. The prototype showed expected-linear scaling for repeated integer membership and reduced allocation in a decoded-record projection fixture. The unchanged application runs did not meet the requirement for incremental acceleration across three libraries. The prototype and all samples are retained on the experiment branch. [Design, scope and verification](../../docs/research/GENERALIZED_DATAFLOW_FUSION.md)

The transparent runs compared stock CPython 3.12.14, compiler-free Epona at `e533920`, and the compiler-free candidate on an AMD EPYC 9V74 Linux x86-64 host. Each block shuffled fresh workers. `complete_ns` includes the first call, attachment calls, and warm calls. `process_ns` also includes process startup, imports, fixture setup, telemetry and shutdown. Benchmarks that build inputs outside the timed calls record that preparation in process wall time. CPU time and peak RSS are recorded per worker. Epona compilation time and code-level hits are reported where available. Tracemalloc ran in independent warm samples and measures peak live traced Python bytes. Native allocation-event counts were unavailable.

### Transparent diagnostics

Median milliseconds from five fresh blocks. The complete column includes four initial calls plus six warm calls, with a single warm call for 10,000-item membership. The large membership calls each scan 10,000 possible keys and issue 10,000 probes. [Confirmation checks and raw data](results/dataflow-diagnostics-confirmation.json.gz)

| Workload | Stock warm | Frontier warm | Fusion warm | Stock complete | Fusion complete |
| --- | ---: | ---: | ---: | ---: | ---: |
| Generator to integer sum, 10,000 values | 0.229 | 0.232 | 0.089 | 2.440 | 3.883 |
| List producer with sum, count and repeated sum, 10,000 values | 0.229 | 0.252 | 0.325 | 2.306 | 6.352 |
| Projection and fold, 10,000 decoded tuple rows | 0.634 | 0.538 | 0.713 | 6.930 | 11.392 |
| JSON decode, projection and fold, 10,000 rows | 3.110 | 3.194 | 3.177 | 31.513 | 36.400 |
| Membership, 200 items and probes | 0.161 | 0.166 | 0.012 | 1.639 | 2.944 |
| Membership, 2,000 items and probes | 22.082 | 24.343 | 0.122 | 222.493 | 27.632 |
| Membership, 10,000 items and probes | 594.070 | 598.587 | 0.834 | 2,913.556 | 618.391 |

With both input lengths rising from 2,000 to 10,000, stock membership time grew 26.9× and fusion time grew 6.8×. At 10,000 the candidate was 4.7× faster in the whole call batch and 4.4× faster including process startup. On the small and generator fixtures, warm savings failed to recover attachment costs within the measured batch. Warm traced peak in the 10,000-row projection fell from 249,008 Python bytes on stock and frontier to 416 bytes on fusion. The list-producer warm traced peak was 448 bytes on both Epona revisions, which does not resolve allocation differences in their native buffers. The million-record, sparse, nested and duplicate sweeps include outcomes where ordinary CPython beat the VM. [Allocation traces](results/dataflow-allocations.json.gz) · [Initial size and representation sweep](results/dataflow-diagnostics.json.gz)

### Unchanged application code

The suite ran the existing pyperformance spectral norm, fannkuch and held-out DeltaBlue workloads through their installed Python sources, plus the existing application census fixtures and public calls to JSON Schema, Pydantic, CSV, NetworkX, Django, Jinja2, Ape and Web3.py. Frontier Tier 1, Tier 2 and VM wins remained visible on the previously accelerated workloads. No new Tier 3 hits could be attributed to the dataflow pass. All application result digests agreed after retesting Black against a fixed source snapshot. Its formatter input file changed during the first confirmation run. A separate five-block confirmation measured Black at 115.2 ms stock, 114.0 ms frontier and 114.2 ms fusion, with no Tier 3 compile triggers. Stdlib JSON decode medians in the same run were 76.3, 73.8 and 76.0 µs. [Initial application samples](results/dataflow-application.json.gz) · [Application confirmation](results/dataflow-application-confirmation.json.gz) · [Black rerun](results/dataflow-held-out-black.json.gz) · [Unsupported-code confirmation](results/dataflow-unsupported-confirmation.json.gz)

The existing regression gate passed all native-hit requirements and timing tolerances over three interleaved pairs. The first gate attempt used the alternative-engine environment, so `haversine` selected its own Numba implementation and the frontier native-hit assertion failed. The passing run used a separate environment that matched CI's dependency selection. [Three-pair gate measurements](results/dataflow-regression-gate.json.gz)

### Alternative engines and APIs

The transparent diagnostic matrix includes stock CPython 3.11–3.15, PyPy 3.11, initialized CinderX on 3.14, and the two Epona revisions. All valid-input digests agreed. On the malformed JSON fixture, PyPy reported a different error message and offset. All five stock CPython minors, both Epona modes and CinderX agreed. [Interpreter matrix](results/dataflow-interpreters.json.gz)

The equivalent API comparison includes JSON decoding and output aggregation in each call. NumPy and Numba include conversion from decoded Python objects to typed arrays. Polars and DuckDB parse the input through their APIs. orjson, msgspec and simdjson produce fully materialized Python records before the same aggregation. The manually fused Zig executable reads JSON from stdin, decodes to native typed rows, aggregates and prints the result. Its wall time includes subprocess launch and pipes. These alternatives use the common exact-integer fixture domain. The 10,000-row comparison measured a 1.73 ms median warm call for msgspec, 1.76 ms for orjson, 2.23 ms for Polars, and 3.07 ms for standalone Zig. A separate phase comparison measured 2.50 ms for CPython JSON decode alone and 3.16 ms for decode plus aggregation, so decoding and materializing objects account for much of this fixture's time. The parser contract probes exposed behavioral differences in malformed input, non-finite numbers and large integers among the alternatives. The transparent pass keeps the CPython parser. [API-changing comparison](results/dataflow-alternatives.json.gz) · [Separate parser contracts](results/dataflow-parser-contracts.json.gz) · [JSON phase checks](results/dataflow-json-phases.json.gz)

### Reproduction

From the repository root, configure a CPython 3.12 environment with the installed application and alternative packages listed in the measurement environment. Build native extensions for the baseline checkout and candidate checkout. Each worker runs the original workload in an isolated process. The engine option accepts a Python executable followed by an optional source root for the Epona distribution. An optional `--trace` run captures warm Python allocation peaks independently of timings. [Measurement environment](results/dataflow-environment.txt) · [Runner](dataflow.py)

```sh
python benchmarks/competitive/dataflow.py \
  --engine "stock=$PYTHON" \
  --engine "frontier=$PYTHON,$FRONTIER/src" \
  --engine "fusion=$PYTHON,$CANDIDATE/src" \
  --samples 5 --calls 6 \
  --case membership:200:list --case membership:2000:list \
  --case membership:10000:list --case records:10000:tuple \
  --output "$RESULTS"
```
