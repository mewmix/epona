# Partial native execution

## Consolidated baseline

`research/partial-native-execution` starts at `43acca0`. Fetch and remote
head enumeration found 21 heads including main. No selective-interception
head was advertised. The newest research tip, fused-json-frontier
(`d8234e0`), has the same tree as main.

Compared trees, including tests and evidence, against algebraic-complexity-frontier
(`ed85fb7`) and semantic-lifting-frontier (`d17294f`). The latter includes
the former, adds lifting tests and extends semantics guards. Main retains
those tests unchanged, including the signed-zero and quotient cases, and
retains the lifting VM. Keep the newer aggregate provider, extracted
`moment_ir.py`, deferred planner imports, JSON witness layouts and native
bridge. Replacing the older files wholesale would undo these changes.
The only paths in either tree missing on main were
`benchmarks/competitive/results/moments-{pilot,c12,c14}.json.gz`.
Restored the original blobs and checked gzip integrity. Workload-frontier
also has no missing paths. Historical captures remain historical.

Local baseline on GIL CPython 3.12.14, Zig 0.14.1 ReleaseFast and GCC
passed all 100 tests in test_aggregation, test_semantic_lifting,
test_semantics_guards and test_fused_json. This Python's sysconfig names
an absent clang, so the build used LDSHARED set in sysconfig to gcc -shared.
