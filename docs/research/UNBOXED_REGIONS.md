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

## Projecting dictionary rows

The same VM record operations also consume exact lists and tuples of exact
dictionaries on CPython 3.12. Admission currently requires one positional
input, one iteration, no closure, at most 512 bytecode bytes, 128 through
262,144 rows and one to eight literal string field names. Each projected
field has a typed slot so the existing initialization proof covers reads
in conditional blocks and through local aliases. The projected columns
do not determine the dictionary's length or iteration order. Operations
that require the full object, including returning a field by identity,
stay in Python.

The guarded hook checks every row under the GIL. Only CPython tables with
exact Unicode keys qualify. A cached entry position is usable only when
the entry holds the actual requested key. Reordered, split or separately
decoded keys use the existing guarded dictionary lookup. General-key
tables, dict subclasses, missing keys, integer subclasses, booleans,
noncompact integers and other projected value types cause fallback.
Unreferenced values can have arbitrary types. Each call packs just the
requested compact integers as native-endian signed 32-bit fields. The
VM widens them to checked i64 values. The temporary buffer is bounded by
8 MiB and released on every exit. No row or value is cached across calls.

One private append-only integer list with a single ownership transfer can
be reduced to checked sum and count slots. Mutation through another name,
escaping the list, or an unsupported read prevents this rewrite. Python
replays the original loop after a guard failure, so a missing key on an
untaken branch raises no error. A callback that changes a later row sees
the original objects. The tests include equality collisions, heterogeneous
values, callback ordering, repeated aliases, key deletion and reinsertion,
arbitrary-precision overflow, and preservation of returned identity.

### Retention decision

The unchanged [dataflow runner](../../benchmarks/competitive/dataflow.py)
labels the record fixtures as diagnostics. Its `records` function filters
rows, appends a computed value to a local list and returns its sum and
length. The `decode_records` fixture also decodes JSON on every invocation.
This is separate from the original independent packet application.

Seven randomized fresh-process blocks compared CPython, the packet
checkpoint `24c298f` (labelled `packet`) and this extension on Linux x86-64,
CPU 0, CPython 3.12.14. Native builds used Zig 0.14.1 ReleaseFast and GCC.
The benchmark disables runtime compilation. Each worker makes a first call,
three attachment/warmup calls and 32 timed calls. Total process time includes
startup, setup, the entire invocation series, telemetry and shutdown.

| Fixture | Stock process ms | 24c298f process ms | New process ms | Paired process gain vs 24c298f | Warm ms before → after | Hits before → after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50,000 list rows | 173.96 | 178.10 | 132.73 | 1.330× | 2.761 → 1.478 | 0 → 35 |
| 50,000 tuple rows | 168.34 | 172.22 | 130.39 | 1.318× | 2.736 → 1.451 | 0 → 35 |
| Decode and process 50,000 rows | 666.48 | 697.80 | 640.88 | 1.069× | 17.007 → 15.368 | 0 → 35 |
| 50,000 rows, 1% selected | 106.74 | 109.05 | 112.43 | 0.984× | 0.910 → 0.924 | 0 → 0 |
| 32 list rows | 58.61 | 62.25 | 62.85 | 0.980× | 0.0015 → 0.0014 | 0 → 0 |

Times are column medians. Gains are medians of within-block ratios.
All three large dense workloads improved in all seven blocks against both
controls. Digests matched. The only native function in these runs was
`records`, with the projected-record and append-only optimizations. JSON
decoding stayed in CPython. The list workload had a 3.260 ms median first
call, 2.85 ms median compile time and 8.723 ms total for the following
three invocations. The first call still runs interpreted.

In the pilot, eager projection hurt sparse inputs. The final cost check
looks for an IR branch where zero in one column skips the rest of a row.
With multiple requested columns it samples at most 31 evenly spaced rows
and declines if fewer than four sampled values are nonzero. This heuristic
is rechecked on each invocation and cannot bypass full validation. It
recovered warm parity on the sparse case. The first specialization still
cost 3.01 ms there. The 32-row case never compiled.

The unchanged packet application retained 120 of 120 timed native hits
in every block. Median process times were 131.00 ms before and 130.78 ms
after, a paired 1.002×. Warm medians were 0.3023 and 0.3061 ms, a paired
0.981×. Both comparisons varied across blocks.

[Record samples](../../benchmarks/competitive/results/dictionary-regions.json.gz)
· [Pilot before the sparse guard](../../benchmarks/competitive/results/dictionary-pilot.json.gz)
· [Packet control](../../benchmarks/competitive/results/dict-packet-control.json.gz)

To reproduce with a built `24c298f` worktree at `../epona-packet` and the
same interpreter in both builds, run the following from the candidate root.

```sh
python benchmarks/competitive/dataflow.py \
  --engine stock=$PWD/.venv/bin/python \
  --engine packet=$PWD/.venv/bin/python,$PWD/../epona-packet/src \
  --engine candidate=$PWD/.venv/bin/python,$PWD/src \
  --case records:50000:list --case decode_records:50000:list \
  --case records:32:list --case records:50000:sparse --case records:50000:tuple \
  --cpu 0 --calls 32 --samples 7 --output /tmp/dictionary-regions.json
python benchmarks/independent/paired_objects.py --baseline-src ../epona-packet/src \
  --candidate-src src --cpu 0 --blocks 7 --case packets --calls 120 \
  --output /tmp/dict-packet-control.json
```
