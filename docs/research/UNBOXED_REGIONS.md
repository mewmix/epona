# Guarded unboxed regions

On GIL-enabled CPython 3.12 the ordinary Tier 3 loop threshold can attach a
whole function to the existing Zig VM. Immediate math admission, complete
kernel matching for existing IR and indexed aggregation retain their existing
paths. The new representation needs no runtime compiler or configuration.

## Proof and fallback

The lifter interprets at most four positional calls with up to 128 bytecode
bytes per helper. Helpers must be straight-line Python functions. A helper
using names shares its caller's global and builtin namespaces. Its local
bindings hold the caller's typed registers. A returned tuple, fixed-key dict
or short list can flow directly to another helper. The outer function can
also keep aliases in a single block. Numeric products have at most eight
fields. Lists and literal string-key records currently require at least two
fields. Indexing needs a proven in-range singleton or a known field name.
The analysis tracks integer intervals through short SSA chains, including
masks and checked arithmetic. Unproven overflow still exits the VM.

Only read-only uses qualify. Mutation through an alias, uncertain lifetime,
an escaping mutable product, uninitialized locals, and observable sharing at
the return boundary decline. The outer return can materialize computed
scalars or a tuple of independent results. The verifier follows the possible
definitions of each returned slot, including a zero-trip definition. A
nonempty record stream can prove that a loop body replaces an initial
accumulator before exit. Float operations keep their evaluation order.

The hook reuses the context-kernel ABI, closure checks and namespace epochs.
Weak function and code guards cover the caller and each inlined helper.
Local monitoring, tracing, GC callbacks and impending generation-zero
collection bypass execution. A late miss discards native state and runs the
original frame from the start. No Python mutation or user call precedes it.

## Binary records

An exact captured `struct.Struct` over exact bytes is a source of virtual
tuples. Supported formats begin with `<` or `>` and contain one to eight
numeric fields from `bBhHiIfd`. The hook checks the current format on every
call, including in-place reinitialization, and borrows captured bytes for
that invocation only. Argument bytes also work. The VM checks nonzero length
and divisibility by the stride before reading any field. Each requested field
has a checked byte offset and an explicit byte order. Unread fields can be
removed without removing the length check. There is no whole-workload opcode.
Empty or truncated buffers, custom iterators, mutable buffers and unsupported
layouts use CPython.

## Independent application evidence

Linux x86-64, CPU 0, CPython 3.12.14, Zig 0.14.1 ReleaseFast baseline.
Seven shuffled blocks used fresh workers and the unchanged supplied
`epona-diverse-profile.py` factory. Each worker ran four initial invocations
followed by fixed work. The runner checked the first, second and final digests
and compared hashes across workers. Process time includes interpreter startup,
imports, installation, fixture setup, all calls, telemetry and teardown.

| Packet run | First ms | Second ms | Warm ms | Process ms | Timed Tier 3 hits |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stock, 12 calls | 1.276 | 1.310 | 1.256 | 99.85 | 0 |
| 252afb2, 12 calls | 1.285 | 1.302 | 1.288 | 115.90 | 0 |
| Candidate VM disabled, 12 calls | 1.276 | 3.995 | 1.280 | 107.67 | 0 |
| Candidate, 12 calls | 1.306 | 3.441 | 0.283 | 95.27 | 12 |
| Stock, 250 calls | 1.329 | 1.340 | 1.332 | 424.39 | 0 |
| 252afb2, 250 calls | 1.311 | 1.265 | 1.334 | 430.12 | 0 |
| Candidate VM disabled, 250 calls | 1.371 | 4.044 | 1.315 | 424.00 | 0 |
| Candidate, 250 calls | 1.338 | 3.565 | 0.296 | 167.89 | 250 |

Medians above are per column. Median paired process speedups versus
252afb2 were 1.28× and 2.53×. All seven blocks favored native execution
in both runs. The second invocation pays for admission. The short panel
also includes the declined regex application and already accelerated
sensor control. Their paired warm ratios against 252afb2 were 0.960× and
0.988×, with process ratios of 0.999× and 1.008×. Only packets gained
coverage here. No general application-wide speedup is inferred.

[Short samples](../../benchmarks/competitive/results/unboxed-short.json.gz)
and [sustained samples](../../benchmarks/competitive/results/unboxed-long.json.gz)
include output digests, source hashes, compilation records and timings.

Build both checkouts for the same interpreter, then run the following. For
the sustained run use only `--case packets` and set `--calls 250`.

```sh
python benchmarks/independent/paired_objects.py \
  --baseline-src ../epona-immediate/src --candidate-src src \
  --cpu 0 --blocks 7 --case packets --case regex --case sensor \
  --calls 12 --output /tmp/region-short.json
```
