# Optimization roadmap

Decisions here apply to the locked fixtures on the [workload frontier](WORKLOAD_FRONTIER.md). No experimental path ships in Epona.

## Measured opportunities

Rank by payoff on complete processes, breadth of reuse and guard complexity. Amdahl sensitivity uses (1 / (1 - f + f / s)), where f is the share of a stock run and s the assumed local speedup. Use a common **hypothetical 2×** to compare candidate CPU regions, since a profile alone cannot predict implementation speed. The last column folds in the ratio of stock warm CPU to total process wall from the longer experimental driver. It assumes the measured CPU share carries over and startup is unchanged. Times from instrumented profiles never replace process samples.

| Rank after testing | Region | Stock self CPU share | Current precompiled hits in case | 2× local to transaction | 2× local to process |
|---|---|---:|---:|---:|---:|
| 1 | jsonschema validation, 96 records | 64.59% in jsonschema | 0 | 1.477× | 1.293× |
| 2 | NetworkX adjacency key views | 33.68% | 0 | 1.202× | 1.099× |
| Rejected | Pygments ordered regex rules | 79.72% | 0 | 1.663× | 1.386× |
| Related, untested | Rich highlighting and regex | 21.34% | 0 | 1.119× | Unknown |
| Defer | Ape trie byte expansion | 3.77% of the warmed scenario | 0 joined Tier 3 | 1.019× | Below this if other phases are unchanged |

These buckets are candidate areas. A pattern matcher can affect less than the bucket. A complete substitution can remove work outside it, including built-ins and allocator traffic. The graph bucket includes other uses of the same methods. CPU estimates from cProfile exaggerate high-frequency call costs.

## Experiments

After the stock and admission profiles, each candidate ran in its own process with precompiled Epona. The other arms ran the original public-API transaction with stock and precompiled Epona. Seven randomized blocks per fixture. Values below compare with stock unless labeled otherwise. The warm column is the measured transaction ratio, not a measurement of the internal target alone.

| Experiment | Warm | Complete process, 95% interval | Process vs precompiled | Decision |
|---|---:|---:|---:|---|
| Schema success check with residual predicate | 69.08× | 3.164× [2.828, 3.444] | 3.232× | Pursue safe automatic admission |
| Integer key view materialization | 1.531× | 1.172× [1.118, 1.343] | 1.187× | Pursue guarded lowering |
| Group consecutive regex rules | 1.035× | 0.953× [0.913, 0.988] | 0.949× | Reject |

* **Validation** ran 128 repeated passes. The profile counted 3,072 calls each to descend and evolve across eight passes. Structural flags and argument types blocked Tier 3. The existing Tier 2 hook covers validate/is_valid and does not admit this iter_errors pattern. The prototype uses Epona's native schema arena for a sufficient shape check, applies residual regex checks and falls back to the validator for errors. It changes the benchmark driver only. Invalid numbers, booleans and labels were compared against upstream errors. Medium implementation cost. Guard schema mutation, lazy iteration, custom type and format checkers, subclasses and error order. A bounded schema copy and compiled pattern add memory and first-use cost. Test other validators before generalizing.
* **Graph processing** ran 24 repeated graphs with 240 vertices each. Eight profiled runs yielded 32,616 resumes in the intersection generator and 62,600 calls to each membership layer. The existing exact set path cannot assume mapping views are plain sets. A scoped replacement for the standard library KeysView intersection builds two temporary sets only within the known integer graph workload and restores the original in a finally block. It assumes callback-free stable mappings and accesses their underlying iterables. This is intentionally unsafe for arbitrary mapping views. Medium to high cost. Start with exact backed views, preserve reflected operations, key identity, hashing and mutation semantics. Reuse set algebra and prepared snapshots. Temporary space is linear in both degrees. The harness explicitly includes neighborhood intersections alongside upstream construction, clustering and traversal. No claim about all NetworkX programs follows.
* **Lexing** ran 48 renders. In 15 profiled passes Pygments made 341,595 regex match calls. Rich also made 182,856 in eight passes. Generator flags block the lexer. The prototype builds an instance-local rule table grouping only contiguous capture-free, same-flag, no-transition rules. Higher compilation and table construction costs erased the small warm gain. General handling of captures, priority, callbacks, flags and state changes has high semantic cost. Avoid a new regex engine.

## Third investment

After schema and view guards, prioritize **reducing failed admission and compilation cost** over adding another kernel. This is a recommendation from baseline data, separate from the three experiments. On Ape test, the median Zig compile counter was 197 ms for a 3,526 ms process, roughly 5.6% if all of that time lies on the critical path. Halving this component alone corresponds to 1.029×, eliminating it to 1.059×. The precompiled application already has thousands of Tier 1 hits. It is the incremental compilation that needs to pay off. Checkpoints for this work should include SQLAlchemy hydration, unsupported web requests and developer commands alongside spectral norm and existing math controls. Reuse profitability checks and dependency invalidation, keep any negative cache bounded and invalidate on type and binding changes. Complexity is moderate. Incorrect negative decisions can suppress legitimate later specialization. Do not claim those other applications share Ape's cost distribution.

## What the census did and did not find

The naturally hot cases include repeated escaping in the official Django template, native VM arithmetic in spectral norm, recursive validation, trie byte expansion and repeated serialization. NetworkX's graph fixture exposes intersections through Python views. Py-evm's opcode dispatch is a candidate for traditional dynamic specialization, with diverse callback and mutation boundaries. Pygments and Rich share lexical work. NumPy, Polars, orjson, coincurve and OpenSSL controls gave no persuasive evidence for replacing native loops. There is no demonstrated high-CPU repeated equality or range scan, prefix sum, affine/floor sum, polynomial substitution, dependency-resolution loop, or independent indexed aggregation win in this campaign. Source appearances and Epona's constructed controls earn no application credit.

Reproduce the experiments with the commands in [WORKLOAD_FRONTIER.md](WORKLOAD_FRONTIER.md). Inspect the [ranked upstream frames](../../benchmarks/competitive/results/workload-frontier/hot.csv) and [raw trials](../../benchmarks/competitive/results/workload-frontier/experiments.jsonl.gz) before using these estimates.
