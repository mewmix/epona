# Fused JSON frontier

Status: experimental. Research base a309ff5, follow-up algorithm control 6685fcc. The branch integrates semantic-lifting research on top of the qualified main release and vendors simdjson 5.4.1. See the [optimization ledger](../../benchmarks/empirical/OPTIMIZATION_LEDGER.md) for each checkpoint, including rejected approaches and the sanitizer-detected lifetime defect fixed in 10a.

## Results and scope

The native C++ parser was selected over the tested Zig ports. The default runtime remains opt-in: EPONA_SIMD_JSON=decode selects guarded materialization and EPONA_SIMD_JSON=1 additionally enables eligible parse-consume regions. Both use the existing runtime and CPython fallback. Fusion validates the whole document, projects supported fields and reuses the existing Zig aggregation and moment machinery. Native parser storage and final Python output remain allocated.

Seven-block Linux comparisons recorded 1.95–2.93x large-document decode throughput versus stock, but only 0.50–0.64x fastsimdjson throughput. The repaired constructed mathematical panel achieved 3.38–155.73x warm versus fastsimdjson followed by the original Python computation, with all 350 expected fused hits. Grouped and distance diagnostics were reliably faster end to end; the distance panel reached 4.87x stock process speedup. Tiny decode and several short workloads regressed. The matched on/off upstream probes showed warm JSON-specific gains for Ape config (1.80x), SGLang request processing (1.63x), Web3 (1.59x), pyperformance (1.34x) and Requests (1.32x), but no upstream fused projections or robust enclosing-process gains. No inference claim.

CinderX and PyPy in the prior campaign used standard json.loads, not fastsimdjson. The constructed distance case changes complexity from O(n*m) to O(input bytes+n+m). The independent [manual algorithm control](../../benchmarks/competitive/fused_json/ALGORITHM_CONTROL.md) confirms factorization is important but was measured on a different host and must not be used as a paired comparison with the Linux fused campaign.

The post-repair sanitizer run passed 11 focused tests; recorded opt-in panels report 77 passes per CPython 3.12–3.15 and 32 applicable on 3.11. Full cross-platform wheel qualification remains open. Preserve opt-in status. Do not merge the experimental runtime as a general default on the strength of these diagnostics.

## Evidence and next steps

- [Raw results](../../benchmarks/competitive/results/fused-json/)
- [Original Linux harness](../../benchmarks/competitive/fused_json/)
- [Mac validation procedure](../../benchmarks/competitive/fused_json/MAC_VALIDATION.md)
- [Repaired sanitizer log](../../benchmarks/competitive/results/fused-json/sanitizer-after.txt)

Run the portable Mac validation before considering release integration. The missing competitive control is a same-host comparison with manually factorized materialized parsing; the new runner includes it alongside stock, published release, decode-only, candidate-off, and fused execution. Compatible CinderX + SIMD and PyPy + SIMD remain separate follow-up measurements. No general adoption or portability claim is implied.
