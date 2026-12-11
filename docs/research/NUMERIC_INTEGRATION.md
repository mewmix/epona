# Native decimal conversion integration

Epona reuses Zig 0.14.1's `std.fmt.parseFloat` and shortest-round-trip `std.fmt.formatFloat`. It supplies bounded decimal grammar validation and CPython's fixed/scientific layout rules. A targeted ABI comparison used 121,206 finite values, including random binary64 bit patterns and neighbors of decimal powers. Both Zig and the accepted fast_float/Dragonbox kernels matched CPython bitwise on reading and byte-for-byte on formatting, with zero declines on these repr strings. This justified reusing Zig despite small primitive timing differences in the ctypes run. [Primitive comparison](../../benchmarks/competitive/results/zig-decimal-reference.json)

Enable `epona.install(enable_decimal_json=True)` for the experimental Tier 2 integration. Standard `json.loads` uses CPython's scanner grammar and a guarded native float callback on its default decoder. Custom decoders and hooks keep their existing behavior. Standard `json.dumps` can use a bounded native writer for exact containers, ascii strings that need no escaping, and supported formatting options. An unsupported value, overly deep structure, nonfinite float or incompatible encoder setting uses CPython. Integers still use CPython's conversion and digit limit. The same decoder feeds the existing Tier 2 validator through `CompiledSchema.try_validate_json`. The reusable native surface is `core.try_parse_decimal` and `core.try_format_decimal`, with guard fallback for inputs outside the proven domain.

Five paired fresh-process blocks compared the runtime flag, current Epona with the flag disabled, and the accepted source-level prototype. Native counters confirmed the integrated paths executed. This initial timing capture counts conversions during input setup as well as the timed calls.

| Case | Warm gain over flag-off Epona | Warm gain over accepted research |
| --- | ---: | ---: |
| Canada JSON decode | 1.73× | 0.65× |
| Numeric records decode | 1.39× | 0.81× |
| Canada JSON encode | 5.66× | 1.85× |
| Numeric records encode | 3.84× | 1.60× |

The Stable ABI decoder preserves grammar and platform portability, but goes through CPython's parse callback boundary and trails the source-patched scanner. The writer avoids many individual Python output pieces. Its ASCII and default-format guards limit where the measured gain applies. Keep both paths opt-in pending broader serializer contracts and qualification. The bridge uses no new runtime dependencies. [Paired reads](../../benchmarks/competitive/results/integration-numeric-read.json.gz) · [Paired writes](../../benchmarks/competitive/results/integration-numeric-write.json.gz)

## Runtime counters and dispatch

`epona.stats()["tier2"]["json_decimal"]` reports native encoder attempts, successful documents, fallbacks, bytes emitted, and converted floats. Decode counts refer to individual float lexemes presented by CPython's scanner. Decode bytes count the successfully converted lexemes. The scanner owns document decoding, so original input encoding and documents that never call `parse_float` are outside those counts. Tier 2 also reports successful encoder documents and successful float conversions by provider. `reset_stats()` resets the runtime's measurement window.

Set `telemetry_level=2` to add guard reasons, including encoder options and unsupported root or nested representations. Keep level 1 for ordinary timing. Supported empty containers now decline before allocating an output buffer. The measured numeric inputs justify retaining the opt-in path. Warm observations for float counts and failed encoding guards can inform a future dispatch rule. A document-length cutoff alone cannot distinguish a numeric document from text with similar length, and an advance walk would duplicate work in the encoder.
