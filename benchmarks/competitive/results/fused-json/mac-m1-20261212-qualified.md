# Apple M1 fourth qualification — 945329c

Independent user-returned archive. Commit 945329c27996936becb1d10e9db78220ef5ac157; Apple M1 native arm64, 16 GiB, macOS 27.0.1, CPython 3.12.12. Exit status 0. Focused tests 17/17, full regression suite 287/287, no failures or skips. Both native extensions loaded. All four Mach-O minimum deployment versions 11.0, matching wheel metadata; actual execution on macOS 11 is not established. The Ethereum reference dependency repair now allows the full parity test to execute and pass.

Primary seven-block panel and two three-block diagnostics: 436 independent workers, zero reported worker errors or digest mismatches; 277 projected invocations, zero document materializations in projected workers. All 36 disabled/decode-only diagnostic workers recorded zero compile triggers.

| Case | Warm fused/stock speedup | Process speedup |
|---|---:|---:|
| decode | 1.9449 | 0.9768 |
| tiny | 0.9925 | 0.8910 |
| total | 6.3020 | 0.9938 |
| squared_total | 6.5794 | 0.9965 |
| filtered_total | 5.5399 | 0.9944 |
| grouped_total | 34.4223 | 1.8711 |
| distances | 134.2145 | 3.3766 |

Distance first call 2041.541 µs; warm 234.8335 µs; compiler admission 1.692 ms. Previous separately timed run: first 2182.583 µs, warm 234.927 µs, admission 1.8344 ms. Admission reduced by about 7.8%, but runs are not paired across commits. Warm speedup versus manually factorized fastsimdjson: 3.6832x (paired); full-process ratio 0.9427x. Plain decode-only 756.031 µs vs fastsimdjson 638.073 µs. Tiny diagnostic summation stock 6.878 µs, disabled 6.862 µs, decode-only 6.906 µs; no recurrence of generic admission penalty.

## Cold import trace

Instrumented distance phase medians in µs: imports 1326.25, backend guard 18.042, normalization 188.625, bindings 8.25, field and polynomial 30.25, compiler witness 99.0, arena/provider 7.542, tail 2.375, attach 4.083. Imports are 78.6–78.9% of recorded phase time. Prior run import median 1492.166 µs.

Separate CPython importtime trace, inclusive/self µs: json_region 1653/199; lifting 1078/117; reductions 483/171; moments 479/105; descriptors 377/271; typed ir 375/155; types 221/221; prepared 112/112; bytecode_frontend 200/200. Inclusive values overlap and are not additive. The general aggregation planner no longer appears on the cold JSON path. The benchmark harness already imports typing and dis indirectly, so this trace is not a minimal-application startup measurement.

Next narrow experiment: reuse the identical MomentIR implementation in a dependency-light module, retain the original import alias, and defer the prepared typed-VM type lattice until its own admission. Preserve the full compiler witness and runtime guards. No materializer or admission-threshold changes; savings require actual measurement.

## Provenance

- Original archive SHA-256: 1608051b3191ed878fea06e1b3d2b75f37bbcbc4cabd5fe6088e01db696225fa
- samples.jsonl: 99a3ccac36d379e411522e8ecf0d571cae5ed6dc1e2daf6f207cc49d9f702d53
- diagnostics/16-1/samples.jsonl: 6272da20ec5f24122f32ea2497521a85d95441974a163bf8363a0f469b2ce78d
- diagnostics/4096-128/samples.jsonl: a9fe00a29ddfd121cbdcd8dec38accc5edb03c7e86790bfde28b393f1577cf09
- import-trace.log: 4d1f652d757e206dd5cc8c69e8951fd6c48b13ad18fef1495c398a14bf7d7f71

Original archive retained separately. This report intentionally omits user-local paths and unrelated checkout files.
