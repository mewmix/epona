# Where Epona helps today

Research snapshot of e61cf9a57387a7c30bf9053ab9c8b3f5c6425d4e, Linux x86-64, 2026-12-12. All changes are in benchmarks and documentation. The evidence supports selective deployment.

* **Try precompiled Epona** for repeated flat Ethereum codec work, template rendering dominated by conditional escaping, and numerical loops that actually enter typed regions. Verify the application has those hot paths. Epona accelerated the official spectral norm worker by 1.75–1.78× end to end, and its measured reduction by about 3× after warmup.
* **Keep stock as the default** for this Ape project, small CLI jobs, heterogeneous request stacks and workloads already dominated by native libraries. The 42-definition general-purpose process geometric mean was 0.947× on CPython 3.12 and 0.938× on 3.14 precompiled. Zig compilation was a further cost. Unsupported work can regress, especially during import and object-heavy dispatch.
* **Evaluate a traditional JIT** where long-running Python control flow dominates. PyPy won decisively on warmed Richards, nbody and spectral norm. CinderX also won Richards after additional warmup. Short-lived comparisons change direction with compilation thresholds.
* **Prioritize guarded validation and mapping-view work**, followed by lower failed-admission costs. The two positive proofs are upper-level experiments requiring explicit driver changes. No new transparent coverage is claimed.

[All library transactions](../../benchmarks/competitive/results/workload-frontier/LIBRARIES.md) · [Official definitions](../../benchmarks/competitive/results/workload-frontier/independent.md) · [Ape](ETH_APE_PROFILE.md) · [CinderX and PyPy](CINDERX_COMPARISON.md) · [Ranked opportunities and experiments](OPTIMIZATION_ROADMAP.md)

## Complete-process matrix

Seconds, marginal medians, including interpreter, bootstrap, imports, inputs, calls, result checking and telemetry. A row represents one panel process. Consult the linked per-library matrix for first and repeated transaction attribution. Hits are median successful precompiled dispatches across the panel, with time coverage discussed below. A dash marks an unavailable or incompatible comparison. Each non-Ethereum panel uses seven randomized blocks per cohort. Ape test uses 15.

| Cohort and application | Stock | Epona pre | Epona Zig | CinderX | PyPy | Native hits, pre | Primary cost or limitation |
|---|---:|---:|---:|---:|---:|---:|---|
| 3.12 web and serialization | 1.041 | 1.000 | 1.008 | — | — | 1472 | Imports, hydration, validation |
| 3.12 data and science | 2.214 | 2.152 | 2.267 | — | — | 0 | Imports and native extensions |
| 3.12 developer tools | 1.065 | 1.190 | 1.125 | — | 4.326 | 0 | ORM construction and lexer dispatch |
| 3.12 local HTTP | 0.391 | 0.386 | 0.427 | — | 0.924 | 0 | Client setup and sockets |
| 3.12 Ethereum API panel | 1.593 | 1.591 | 1.787 | — | — | See per-case matrix | Imports, cryptography and local VM |
| 3.12 ape test | 3.267 | 3.223 | 3.526 | — | — | 2980 | Discovery, provider and transaction processing |
| 3.14 web and serialization | 0.899 | 0.951 | 1.052 | 2.871 | — | 1472 | Imports and dynamic validation |
| 3.14 data and science | 1.987 | 2.017 | 2.152 | 4.506 | — | 0 | Imports and native extensions |
| 3.14 developer tools | 1.154 | 1.129 | 1.240 | 2.982 | — | 0 | Parsing, ORM and dispatch |
| 3.14 local HTTP | 0.386 | 0.433 | 0.495 | 0.925 | — | 0 | Async client setup, I/O |

The mixed web panel's precompiled hits came from Django. Its hydration transaction did not reproduce the isolated template win consistently. Pydantic on 3.14 appeared 1.33× faster but showed zero precompiled hits. Polars, Beautiful Soup and Pygments also showed favorable samples without matching native activity. Do not attribute those to native execution. On 3.12 SQLAlchemy and botocore recorded warm ratios near 0.46× and 0.71× with no hits. The short transactions include first-use effects even after the first call. Native controls such as orjson, NumPy and OpenSSL clustered near parity. No broad transparent orchestration win emerged.

The [dated public snapshot](../../benchmarks/competitive/results/workload-frontier/popularity.json) is the December 1 ClickHouse 30-day extract from [top-pypi-packages](https://hugovk.github.io/top-pypi-packages/). It counted 2.44 billion boto3 downloads, 678 million jsonschema, 294 million NetworkX, 52 million Django and 5.38 million Web3. eth-ape was absent from the extract. Missing entries are unknown. Counts include automated builds and dependencies and cannot estimate users.

## Study design and limits

* Read the [environment](../../benchmarks/competitive/results/workload-frontier/host.txt), [activation probes](../../benchmarks/competitive/results/workload-frontier/activation.jsonl) and [locks](../../benchmarks/competitive/frontier/locks/). CPython 3.12.14 and 3.14.10, PyPy 8.0.0 targeting 3.12.14, CinderX 2026.11.23.0, GCC 14.2, Zig 0.14.1 and uv 0.13.9. No interpreter mixing within a stock/Epona pair. The Ethereum lock is separate, including its NumPy and pytest versions. PyPy lacks the selected scientific packages, orjson and LibYAML here. Exclude incomplete PyPy panels from process comparisons while retaining their working transactions.
* Fresh processes are interleaved by seeded shuffles. Fixed hash seed, single-thread numerical settings and CPU affinity. The two-CPU quota was shared, with campaigns on CPUs 0 and 2 sometimes overlapping, and short diagnostic probes on CPU 1. The host is not exclusive. Scheduling, frequency, thermal state and OS page cache were uncontrolled. Cold means fresh interpreter and Epona cache unless otherwise labeled. Solidity cold means absent project artifacts. The compiler binary, Zig global cache and installed distributions can already be warm. Do not interpret results as cold filesystem timings.
* Ratios use the median of within-block stock/alternative times. The exact percentile bootstrap uses the distribution of the median of resampled blocks. Ratios of the displayed marginal medians can differ. Intervals are exploratory, unadjusted for multiplicity. Raw workers retain slow cases. Seven blocks characterize large differences better than small ones. The Ape follow-up adds eight blocks with a different CPU and command mix.
* The [worker](../../benchmarks/competitive/frontier/bench.py) measures setup, one call and a fixed repeat batch per case. Library cases run in a fixed order in one process per panel. Imports and compilation can carry across cases. Process and current-thread CPU, GC collection deltas, peak process RSS in KiB and cumulative runtime counters are in compressed JSON Lines. GC deltas are CPython-only. First and last results use deterministic representations or checks of canonical state. These checks cover fixture outputs, not arbitrary side effects. Network servers bind loopback for the library panels.
* [Official results](CINDERX_COMPARISON.md) use unmodified pyperformance worker definitions directly in the cohort environments, with one loop and task zero. 42 of 97 definitions had competitive blocks. Another 54 had only stock compatibility tests. The WebSocket port was occupied. No official release-style calibrated full-suite run, all-task coverage or automatic verification of grandchildren is claimed. Warmups of one and five are finite. Use the longer sample for JIT-sensitive conclusions where available.
* [Census](../../benchmarks/competitive/results/workload-frontier/coverage.json) covers 54 CPython 3.12 cases. Join stock cProfile entries to a separate unprofiled precompiled replay of the same Python code objects. The replay activates after setup and can miss aliases captured at import. Stage counts are mutually exclusive. Event counts overlap. Hooked means admitted for observation. Observed code with no Tier 3 hits can still reach other tiers. Never equate eval counts, total calls and fallback counts. Global invalidations, guards, VM/kernel/Zig compilations, hits and misses are in the runtime snapshots. Full code-level attribution across every engine, tier and subprocess is unavailable.
* Time weighting uses stock exclusive CPU by admission stage and the measured native Tier 3 duration divided by replay wall. The [ranked frames](../../benchmarks/competitive/results/workload-frontier/hot.csv) include source, line, calls and runtime rejection reason. Category labels use bytecode heuristics. Read the actual reason and opcode in preference to the heuristic. The raw census retains every entry. Separate [boundary timings](../../benchmarks/competitive/results/workload-frontier/boundaries.json) include Tier 1 declines. No single all-tier native percentage can be derived.
* cProfile, tracing and monitoring froze Epona probe hits at 4,999 until uninstrumented execution resumed. CinderX still reported compiled and enabled, which does not prove execution under profiling. Memray gathered Python allocator events and positive allocation sizes separately. py-spy initially lacked permission, then sampled the benchmark child. The [flame graph](../../benchmarks/competitive/results/workload-frontier/ape.svg.gz) and disassembly are diagnostics. Linux perf was unavailable and perf_event_open denied cycles, instructions, branch and cache misses. Dispatch cost cannot be isolated by subtracting compilation from wall. No unsupported counter was imputed.
* Existing admission, aggregation and unboxed-region tests passed 44/44 on 3.12. On 3.14 there were 21 passes, 20 skips and three native-hit failures for first-call generator cases. The tested outputs matched before the failed hit assertions. See tests-c14.txt. This research preserves those failures.

## Reproduce

Run from the repository root in a disposable Linux x86-64 environment. Use a fresh checkout to avoid replacing archived measurements. Provide uv, npm, GCC, curl, objdump, CPU 0 and CPU 2, local sockets, permission to sample the launched child and disk for the temporary environments. Dataset collection and setup require network access. Use the checked-in dated download extract for comparisons.

```bash
export W=/tmp/wf
source benchmarks/competitive/frontier/setup.sh
export C=$PWD/benchmarks/competitive
bash "$C/ethereum/prepare.sh"
python3 "$F/bench.py" controls
CPU=2 python3 "$F/bench.py" web,data,tools,http 7 libraries
python3 "$F/official.py" official 7
python3 "$F/official.py" extended 7
CPU=2 python3 "$F/official.py" additional 7
CPU=2 WARMUPS=5 python3 "$F/official.py" steady 7
python3 "$F/bench.py" ape-help,ape-compile,ape-cached,ape-collect,ape-test,ape-foundry,ape-script 7 ape
CPU=2 python3 "$F/bench.py" ape-test 8 ape-repeat
python3 "$F/isolate.py"
CPU=2 python3 "$F/bench.py" crypto 7 crypto-checked
"$W/ape/bin/python" "$F/chain.py" > "$B/backends.json"
for m in stock pre jit; do
    PYTHONPATH="$W/c12-src:$C" "$W/ape/bin/python" "$F/malformed.py" "$m"
done > "$B/malformed.jsonl"
```

For the optional stock compatibility sweep, run the following separately. The original sandbox blocked some socket workers. The extra installs are scoped to individual definitions. The GCC repair step also prepares the upstream vendored 2to3. Run this on a host where local service benchmarks are appropriate.

```bash
python3 "$F/official.py" survey 1
python3 "$F/sockets.py"
bash "$F/extras.sh"
python3 "$F/retry.py"
bash "$F/repair.sh"
```

Diagnostics and experiments use separate processes. The experiments verify the new driver variants independently of the original workload panels.

```bash
PYTHONPATH="$F" python3 "$C/profiling/census.py"
PYTHONPATH="$F" python3 "$C/profiling/census.py" --allocate
PYTHONPATH="$F" python3 "$C/profiling/rank.py"
bash "$C/profiling/diagnose.sh"
bash "$C/profiling/phases.sh"
bash "$C/profiling/spectral.sh"
python3 "$F/experiments.py"
python3 "$F/experiment_report.py"
bash "$F/tests.sh"
PYTHONPATH="$W/c12-src" "$W/c12/bin/python" "$F/verify.py"
python3 "$F/tables.py"
python3 "$F/compare.py" ape-all
python3 "$F/compare.py" ape-tiers
```

Raw archived files live under [results/workload-frontier](../../benchmarks/competitive/results/workload-frontier/). pilot.jsonl.gz is the library smoke pass. crypto.jsonl.gz is the failed assertion run. Use crypto-checked.jsonl.gz for the comparison. The controls are separate from every independent aggregate. The existing competitive harness uses a workloads.py file, so the extensions live under frontier/ instead of a conflicting workloads package.
