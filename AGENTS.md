# Epona — repository engineering guidance

Epona is a transparent native acceleration runtime for CPython. Preserve its existing three-tier architecture, public APIs, and conservative fallback to CPython.

- Read [README.md](README.md), [architecture](docs/ARCHITECTURE.md), [compatibility](docs/COMPATIBILITY.md), [limitations](docs/LIMITATIONS.md), and the [optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md) before changing runtime behavior.
- Work from the newest validated main checkpoint on a dedicated branch. Do not overwrite concurrent work or force-push published history.
- Commit and push each independently validated major checkpoint. Record measured hypotheses, raw samples, correctness checks, native hits, regressions and rejected experiments in the empirical ledger.
- Preserve semantic correctness, reference lifetimes, exception ordering, ABI isolation and conservative fallback. Never count fallback as native execution or weaken tests to pass CI.
- Measure whole-application performance as well as microbenchmarks, including unsupported-frame overhead, cold startup, compilation, warm attachment and steady state. Prefer extending working components to unnecessary rewrites.
- Keep the existing qualified CPython 3.11–3.15 GIL-enabled wheel matrix and compiler-free execution working. Free-threaded CPython and subinterpreters require separate qualification.
- Automatic release CI runs on main; use local tests and optional manual feature-branch CI before integration. Do not enable PyPI publication without explicit authorization.
- Keep current user-facing documentation aligned with implemented behavior. Preserve historical measurements in the ledger, with their original configurations and caveats.

The completed temporary optimization campaign instructions remain available in [repository history](https://github.com/mewmix/epona/blob/420bf9d5d7d8d4749b468fd0b70bb279541b1eb2/AGENTS.md). New campaign-specific directives should identify their branch and baseline explicitly.
