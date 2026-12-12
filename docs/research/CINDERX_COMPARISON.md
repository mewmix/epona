# Competitive runtimes

## Findings from upstream workers

These are short workloads on one shared host. They compare startup, compilation and early reuse. They do not predict a continuously warmed service. Every ratio below divides stock by the other runtime within the same cohort and randomized block. Above one favors the other runtime, including for RSS.

| Cohort | Engine | First | Warm | Warm median | Process | Peak RSS ratio | Worst warm |
|---|---|---:|---:|---:|---:|---:|---|
| 3.12.14 | Epona precompiled | 1.015 | 1.017 | 0.988 | 0.947 | 0.935 | hexiom 0.800 |
| 3.12.14 | Epona Zig | 0.977 | 0.992 | 0.989 | 0.896 | 0.895 | deltablue 0.767 |
| 3.12.14 | PyPy 8.0.0 | 0.256 | 0.455 | 0.528 | 0.496 | 0.229 | pickle_list 0.003 |
| 3.14.10 | Epona precompiled | 1.024 | 1.012 | 0.993 | 0.938 | 0.920 | hexiom 0.711 |
| 3.14.10 | Epona Zig | 0.982 | 1.001 | 0.998 | 0.835 | 0.879 | hexiom 0.769 |
| 3.14.10 | CinderX auto | 0.400 | 0.481 | 0.526 | 0.328 | 0.441 | base64 0.089 |

Except for the median and worst columns these are equal-weight geometric means of 42 per-definition median ratios. Results include extremely short operations and all slow samples. A single warmup can place compilation directly inside the measured value. The [per-definition matrix](../../benchmarks/competitive/results/workload-frontier/independent.md) and [raw-time summary](../../benchmarks/competitive/results/workload-frontier/independent.csv) distinguish first, second and whole-worker observations. General-purpose results exclude Epona's own mathematical controls. This is a subset of pyperformance 1.14.0. No full-suite geometric mean is claimed.

## Warmup changes the answer

With five warmups instead of one on the five previously used definitions, CinderX's Richards result changes from 0.272× to 2.381× stock. Precompiled Epona stays near parity at 0.992×. On 3.12, PyPy reaches 26.06× on Richards after five warmups. In the shorter runs PyPy also reached 10.09× on nbody and 26.41× on spectral norm. This fits a tracing JIT amortizing optimization of hot general-purpose Python. The short PyPy pickle_list observation includes an enormous difference between a microsecond-scale CPython operation and PyPy's measured cost. Retain it in the aggregate.

Epona's clearest counterexamples are spectral norm and Django template rendering. In spectral norm the compiler-free VM compiled three regions and recorded 10,398 hits in a representative worker, versus over 1.35 million calls into generated Zig code with compilation overhead. The VM mode yielded 3.21× and 3.08× warm, and 1.75× and 1.78× for whole workers on 3.12 and 3.14 respectively. PyPy won warm on 3.12 but delivered 1.24× for the worker. CinderX delivered 1.07× warm and 0.44× for the worker on 3.14. Upstream helper vectors, including successively transformed float values, agreed across all runtimes at three sizes.

In the template worker Epona recorded 40,000 Tier 1 conditional escapes with no Tier 3 hits. After five warmups Epona precompiled measured 1.64× on 3.14 versus CinderX at 1.10×. On 3.12 PyPy measured 2.80× versus Epona at 1.53×. A mixed Django transaction with database hydration has much less escape work. The result cannot be assigned to Django as a whole.

Across the five [longer warmup cases](../../benchmarks/competitive/results/workload-frontier/steady.md), CinderX's geometric mean moved from 0.505× to 0.936×, PyPy's from 1.743× to 2.572×. Neither warmup length establishes steady state. The broad panel and this five-case diagnostic have different workload mixes.

## Activation and scope

Stock, Epona and CinderX share the exact same CPython executable in their cohort. CinderX 2026.11.23.0 uses its dynamic public interface, without static annotations.

```python
import cinderx
import cinderx.jit

cinderx.init()
cinderx.jit.auto()
```

The positive probe checked is_enabled, is_jit_compiled, get_compiled_functions and get_compilation_time. The installed thresholds were 1,000 calls and 100,000 bytecodes. Each direct worker wrote a PID-matched sidecar with live diagnostics. 287 of 294 primary CinderX workers reported at least one compilation. The seven logging workers reported none. Enabled and compiled are different facts. An Epona worker also had to report actual eval activity. These checks establish worker activation, without claiming coverage in arbitrary nested subprocesses. PyPy verification uses interpreter identity. No PyPy trace count was measured.

In the mixed application panels, imports and initialization dominate the short runs. On 3.14 the median web process took 0.899 s stock, 0.951 s precompiled, 1.052 s Zig and 2.871 s CinderX. New compilation work is included in elapsed time. CinderX's compilation counter measures compiler effort and can exceed wall time. Avoid subtracting it from elapsed time. Neither the Ape project nor its locked dependency panel had a compatible CinderX or PyPy environment.

## Compatibility sweep

Of 97 manifest entries, 96 produced at least one stock worker result in both cohorts. This includes 42 paired definitions and 54 stock-only compatibility probes. The WebSocket benchmark could not bind its fixed port 8001 in either cohort. The first pass also saw missing packages, blocked sockets, a SQLAlchemy API mismatch and missing 2to3 on 3.14. Separate upstream requirement directories, the bundled 2to3 vendor, GCC for Dulwich and permitted local sockets resolved those failures. The initial failures and retries remain separate. These probes do not enter the competitive aggregate. The timing panel uses fixed cohort-wide package versions, which can differ from upstream's per-benchmark requirement files. The extra stock probes are explicitly labeled with their own dependency locks.
