# Epona

**Native speed. Unmodified Python.**

Epona is a drop-in semantic optimizing runtime for CPython, powered by Zig. It automatically replaces eligible Python computations with native kernels or more efficient algorithms. No decorators, annotations or replacement interpreter. Unsupported code falls back to CPython.

## Install & run

Requires [uv](https://docs.astral.sh/uv/). No Zig or compiler needed.

From your project directory (Windows x64, Python 3.12 example):

```bash
uv add "https://github.com/mewmix/epona/releases/download/v0.1.0.dev32/epona-0.1.0.dev32-cp312-cp312-win_amd64.whl"
uv run epona app.py
```

For Linux, macOS, ARM64 or other Python versions, copy the matching wheel URL from [Releases](https://github.com/mewmix/epona/releases). Release notes include ready-to-run commands. Use `uv init` first if starting a new project, or `python -m pip install <wheel-url>` in an existing environment without uv.

Programmatic activation:

```python
import epona
epona.install()
```

## Quick benchmark

Save as `bench.py`:

```python
def squares(n):
    return sum(i * i for i in range(n))
```

```bash
uv run epona lab bench.py:squares --args "[100000]" --calls 20
```

Compares stock CPython against Epona in three fresh process pairs, checks output digests, and reports first-call and warm timings, speedup and native hits. No Zig required. Replace the file, function and JSON arguments with your own repeatable workload.

## Performance

Compiler-free, default configuration, relative to stock CPython 3.12 ([dev32 qualification](docs/research/INTEGRATION_QUALIFICATION.md)):

| Workloads | Warm | Whole process |
| --- | ---: | ---: |
| Independent Python (28) | 1.43× | 1.04× |
| Holdout (10) | 1.44× | 1.14× |
| Semantic (22) | 3.96× | 1.04× |
| Ethereum (7) | 8.54× | 1.10× |
| Mathematics (13) | 14.23× | 2.42× |

Selected CI benchmarks reach 11.08× geometric mean across 12 transparent workloads using tuned thresholds ([run #32](https://github.com/mewmix/epona/actions/runs/49414581106)). Speedups depend on the workload; unsupported or short-lived programs can be slower.

## How it works

- **Tier 1:** Native library substitutions and SIMD kernels.
- **Tier 2:** Schema-driven validation, decoding and dataflow fusion.
- **Tier 3:** Guarded bytecode analysis, semantic optimization, algorithm selection and optional JIT compilation.

Epona can eliminate computation rather than merely execute it faster—for example, replacing repeated integer scans with indexed aggregation or quadratic reductions with precomputed moments.

## Compatibility

40 prebuilt wheels per validated release: GIL-enabled CPython 3.11–3.15, Linux (glibc/musl), macOS and Windows, x64 and ARM64. Optimization coverage varies by interpreter version. Free-threaded Python and subinterpreters are not supported. Experimental capabilities remain opt-in.

## Development

```bash
git clone https://github.com/mewmix/epona.git
cd epona
uv venv --python 3.12
uv pip install -e '.[dev]' ziglang==0.14.1
uv run python native/build_native.py
uv run python -m pytest
uv run python benchmarks/run_benchmarks.py
```

Source builds require Zig 0.14.1 and platform C/C++ build tools. Add `--zig-jit` to the lab command with Zig installed to benchmark optional JIT compilation. Main CI runs regression tests and publishes versioned GitHub prereleases; PyPI publishing is not enabled.

## Documentation

- [Architecture](docs/ARCHITECTURE.md) · [Compatibility](docs/COMPATIBILITY.md) · [Limitations](docs/LIMITATIONS.md)
- [Integration qualification](docs/research/INTEGRATION_QUALIFICATION.md) · [Optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md)
- [Semantic optimization](docs/research/SEMANTIC_OPTIMIZATION_FRONTIER.md) · [Generalized execution](docs/research/GENERALIZED_EXECUTION_COVERAGE.md)

Origin: [ape-zig-research](https://github.com/mewmix/ape-zig-research).
