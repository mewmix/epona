# Competitive benchmarks

The benchmark categories use separate denominators.

- **A — Transparent execution.** Run the same Python workloads under stock CPython, Epona configurations and alternative engines. `baseline.py` covers the CPython/Epona lifecycle on Linux.
- **B — Specialized implementations.** Compare equivalent outputs with changes such as compilation, annotations, packages or array layouts disclosed. Include conversion when the caller starts with Python objects.
- **C — Native ceiling.** Use native inputs and outputs to isolate algorithm and code generation costs. Report marshaling separately.

[Competitive ledger](COMPETITIVE_LEDGER.md) · [Raw measurements](results/) · [Algorithm provenance](../../docs/research/ALGORITHM_PROVENANCE.md)

## Reproduce the baseline

Use three environments from the same GIL-enabled CPython installation. In the example, `$BASE` is a scratch directory outside the checkout and the repository is at `0bb1b00` plus this benchmark directory.

```sh
BASE=$(mktemp -d)
for environment in stock wheel jit; do
    python3.12 -m venv "$BASE/$environment"
    "$BASE/$environment/bin/python" -m pip install -r benchmarks/competitive/requirements-baseline.txt
done
"$BASE/jit/bin/python" -m pip install ziglang==0.14.1
"$BASE/jit/bin/python" -m pip wheel --no-deps --no-build-isolation . -w "$BASE/dist"
for environment in wheel jit; do
    "$BASE/$environment/bin/python" -m pip install --no-deps "$BASE"/dist/epona-*.whl
done
"$BASE/jit/bin/python" benchmarks/competitive/baseline.py \
    --stock-python "$BASE/stock/bin/python" \
    --wheel-python "$BASE/wheel/bin/python" \
    --jit-python "$BASE/jit/bin/python" \
    --revision "$(git rev-parse HEAD)" --samples 15 \
    --output "$BASE/baseline.json"
```

The source build uses the link driver configured by that CPython. On the recorded host it named an unavailable Clang. The wheel was built with a process-local `sysconfig.get_config_vars()["LDSHARED"] = "gcc -shared"` override and `setup.py bdist_wheel`. The wheel and stock environments had no Zig package.

Every timing block contains one fresh process for each mode in seeded randomized order. The controller pins itself and its descendants to a selected allowed CPU. Each sample executes the same 24 workload calls and checks a deterministic result digest across all modes. `process_wall_ns` includes startup, imports, setup, warm-up where configured, telemetry reporting and shutdown. `wall_ns` times the workload calls and includes on-demand compilation. `warm_jit` warms its process before its timed calls. `cold_jit` starts with an empty Epona artifact directory and a shared Zig toolchain cache. `cold_toolchain` also starts with an empty Zig toolchain cache for the range control. `artifact_cache` loads artifacts from a separate priming process in the wheel-only environment with an empty executable search path. The JIT option stays enabled there because Epona uses it to admit manifest reads.

`stock` checks that Epona is absent. `disabled` initializes Epona with all tiers disabled. Tier 1 and Tier 2 isolation use compiler-free wheels. Tier 3 isolation has Zig available. Tier 1 currently registers opt-in compositions, so zero Tier 1 hits on these transparent workloads are expected. Tier 2 validation tests a real unmodified `jsonschema` validator. JSON decoding is a C-extension negative control. Synthetic range sums are diagnostic candidates. They contribute no application-wide headline.

The timing table uses medians and a paired percentile bootstrap interval on the ratios within each block. This describes sampling variation on this host. A second pass enables `tracemalloc` and native timing. Positive live blocks are snapshot differences. glibc heap bytes are two allocator snapshots, include Python arenas and exclude non-glibc allocators. Neither records allocation-event counts. CPU time and peak RSS for child processes are recorded separately. Runtime counters identify hits, fallback, value deoptimization and rejection reasons. `total_compile_ms` includes manifest attachment and precompiled matching, so consult each function record.

## Coverage status

| Area | Initial coverage and pending comparison |
| --- | --- |
| A runtime matrix | Four unmodified diagnostics on Linux x86-64 across CPython 3.11–3.15, CPython native JIT, PyPy, CinderX, Nuitka, and the compiler-free Epona wheel. Broader engine and platform qualification remains pending. |
| Public suites | Full pyperformance 1.14.0 availability on CPython 3.12 and Epona, and repeated timings for five public workloads. The existing CI benchmark suite and gates remain in place. |
| Frameworks and tooling | Measured JSON Schema and Django template timings, plus pyperformance availability that includes SQLAlchemy. A dedicated framework and tooling comparison remains pending. |
| Mathematics and algorithms | Exact reduction scaling, Richards and DeltaBlue timing, and the integer library sweep. Graph, allocation, B-tree, dynamic programming and broader mathematical application matrices remain pending. |
| Data and serialization | Stdlib JSON negative control and equivalent specialized JSON decoder throughput. Complete CSV, XML and binary protocol competitor comparisons remain pending. |
| Ethereum and systems | Local Ethereum library orchestration and public I/O availability checks. Filesystem, subprocess, production RPC and hardware orchestration comparisons remain pending. |
| B and C | Specialized Python formulas, GMP/FLINT-backed Python libraries and JSON libraries, plus standalone Zig and ACL numeric ceilings. Other specialized and native engines are documented research targets. |

For low-level comparisons, preserve fixed-width domains, exception parity, Python output identities where observable, and materialization costs. Maintain optimization workloads and held-out evaluation corpora as different inputs. Report failures and unsupported cases in the ledger.

## Reproduce the affine comparison

Build a main JIT wheel and an affine checkpoint compiler-free wheel in separate environments as above. The manual exact Python formula uses no optional dependencies. The native Zig comparison uses scalar i128 results with u32 trip counts and excludes Python calling and boxing.

```sh
python benchmarks/competitive/affine_scale.py \
    --stock-python "$STOCK_PYTHON" --baseline-python "$MAIN_JIT_PYTHON" \
    --candidate-python "$CANDIDATE_WHEEL_PYTHON" \
    --cpu 0 --samples 15 --output affine-scale.json

"$MAIN_JIT_PYTHON" -m ziglang build-exe -O ReleaseFast -mcpu=baseline \
    benchmarks/competitive/native_affine.zig -femit-bin="$BASE/native-affine"
taskset -c 0 "$BASE/native-affine" 262144 2000000
```

For the public subset, `pyperformance==1.14.0` selects its own isolated worker environments. Use `-b deltablue,django_template,json_loads,meteor_contest,richards` and record unsupported cases and failures. For compiler-free Epona, unzip the wheel into an otherwise empty directory and set `PYTHONPATH` to `benchmarks/competitive/pyperformance_bootstrap` plus that extracted directory. Set `EPONA_COMPETITIVE_ACTIVE=1`. To collect per-worker hits, set `EPONA_COMPETITIVE_TELEMETRY` to an existing empty directory. Pass those names to `--inherit-environ` and use `--same-loops` with the stock pyperf file. The helper installs Epona in benchmark scripts without changing their workload sources. Worker dependency versions are archived with the results.

Add `--family floor` to the paired scaling command to compare the Euclidean floor reduction. For Category C, build `native_floor_sum.cpp` using ACL v1.5.1 commit `d8ca7f26686f6c78d15d13ca438ea866526e87fb` with `c++ -O3 -march=x86-64 -std=c++17 -I "$ACL_CHECKOUT"`. Run the executable with a trip count and repetition count. The comparison uses only cases where ACL's modulo-64 return represents the exact signed result.

## Integer library crossover

Use a separate Python environment for the two optional native libraries. The benchmark exercises their public APIs.

```sh
python -m pip install -r benchmarks/competitive/requirements-number-theory.txt
python benchmarks/competitive/number_theory.py --samples 15 --cpu 0 --output integer-sweep.json
(ulimit -c 0 && python benchmarks/competitive/number_theory.py --contracts)
```

## Alternate interpreter diagnostics

Use `transparent_matrix.py --reference CPython-3.12=/path/to/python` with repeated `--stock label=/path/to/python`, `--cpython-jit label=/path/to/python`, `--cinderx label=/path/to/python` and `--epona-wheel label=/path/to/python` as applicable. Check the raw version metadata and use `--samples 15 --output matrix.json`. The CinderX configuration defaults to compiling after four calls.

For the Nuitka row, install `Nuitka==4.4.2` in a separate CPython 3.12 environment. Compile `benchmarks/competitive/workloads.py` with `python -m nuitka --module --jobs=1 --output-dir="$BASE/nuitka"`. Copy `benchmarks/competitive/baseline.py` next to the compiled module. Register its interpreter with `--stock Nuitka-3.12=/path/to/python` and pass `--worker-override "Nuitka-3.12=$BASE/nuitka/baseline.py"` so the worker imports the compiled module.

## JSON libraries and arithmetic proofs

Install `requirements-serialization.txt` in a separate environment and run `python benchmarks/competitive/serialization.py --samples 15 --cpu 0 --output serialization.json`. The result includes contract probes independent of the common-domain timings.

The optional verifier uses `z3-solver==5.5.0.0`. Run `python benchmarks/competitive/verify_arithmetic.py` in a research environment. Epona's wheel and normal tests do not import Z3.

## Prepared set algebra

The reference probe retains the original 128-file standard-library corpus selector and requires a C compiler. The native comparisons use the Epona build. The optional SciPy comparator uses exact `int64` CSR entries. The application harness additionally uses NetworkX and accepts a single-record FASTA for its exact 8-mer workload. The qualification ledger records the pinned reference and checksum.

```sh
python benchmarks/competitive/bitset_reference.py --output bitset-reference.json
PYTHONHASHSEED=1729 python benchmarks/competitive/bitset_algebra.py --sweep --gram --output bitset-algebra.json
PYTHONHASHSEED=1729 python benchmarks/competitive/set_workloads.py --output bitset-workloads.json
python benchmarks/competitive/set_memory.py --output bitset-memory.json
epona lab benchmarks/competitive/bitset_algebra.py:overlap --args-factory stdlib_inputs --blocks 5 --json
```

`bitset_controls.py --baseline-src PATH --output bitset-controls.json` pairs startup and unsupported-frame controls against a built baseline source tree and captures the candidate's JIT compile and compiler-free reattachment timings. Run allocation profiling separately from timing. [Measured results and qualification](../empirical/OPTIMIZATION_LEDGER.md#adaptive-set-algebra-on-perfoptimization-precedence)

## Local Ethereum workloads

Build two CPython 3.12 environments with `requirements-ethereum.txt`. Install the Epona wheel in the candidate environment and leave the stock environment Epona-free. Run `transparent_matrix.py` with the stock reference, the compiler-free Epona environment, and repeated `--workload ethereum-ape-calldata`, `ethereum-web3-codec`, `ethereum-eth-abi`, `ethereum-rlp`, `ethereum-checksum`, `ethereum-keccak`, or `ethereum-sign-recover` selections. The runner assigns a temporary Ape data directory. The fixtures use no RPC provider or external account.
