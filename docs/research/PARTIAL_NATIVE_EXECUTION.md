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

## Invocation and exit design

1. Ordinary calls bind arguments in CPython. In PEP 523 mode the interpreter
   passes an initialized frame to `za_eval_frame`. In the default 3.12+
   watcher mode `za_func_vectorcall` instead intercepts positional arguments
   **before** CPython pushes a frame. New functions and an installation-time
   GC scan feed the static screen. Most functions never acquire a trampoline.
2. The C screen in py_frame_adapter.h walks deoptimized opcodes and inline
   cache widths. Code extras hold generation, state and call counts. The
   cold path can attach an immediate kernel or observe a hot signature.
3. The Python callback in pipeline.py runs specialized recognizers, static
   checks and type observation. The frontend normalizes dis instructions.
   The lifter discovers leaders and reachable blocks, simulates the Python
   operand stack with registers, references and virtual products, assigns
   mutable locals to typed slots and joins through merge slots. A forward
   initialization proof rejects reads without definitions. IR blocks end
   in jumps, branches, returns or deopt. SSA register lifetimes, interval
   facts and private product identities are compiler facts, not owned objects.
4. Optimizations, complete-kernel selection, VM lowering or optional Zig
   compilation produce attachments. The VM coalesces copies, encodes
   8-byte instructions and validates operands in the limited-API core.
   Code metadata owns the PIC, capsule, type references and dependencies.
   Guards check current argument representations, namespace epochs, closure,
   type and helper assumptions as required. Borrowed values cannot escape.
5. The native ABI supplies a result reference or a guard failure. A pending
   exception must propagate. Otherwise the fallback marker unwinds the
   dispatcher to the original evaluator or function vectorcall. Success on
   a PEP 523 path also requires correct frame disposal. No existing deopt
   carries a Python stack, dirty locals or resume PC. Checked arithmetic,
   cold raises and speculative virtual objects rely on replay being safe.

### What can cross the boundary

Use an entry prefix ending at an empty stack before a global call. Retain
every initialized local, including values dead to the suffix, since a
callback can inspect its caller. Keep arguments by identity. Only fresh
scalar results need boxing. No cells, handlers, generators, active raised
error, effectful operations or incoming edges. Handled exception context
belongs to the thread. No binding in the suffix is a prefix dependency.

| Outcome | Owner and permitted action |
|---|---|
| Complete | Existing result ABI and cleanup |
| Reject | Discard private values, invoke original on untouched inputs |
| Commit | Transfer owned locals to the original code's frame and enter the evaluator once at the verified PC. Forward its result or exception directly |

The choice of path encodes reason and commit status. No replay bit or
dynamic snapshot is required on complete paths. There is no safe fallback
to the start once the evaluator receives the frame.

### Source review

* [PyPy resume data](https://github.com/pypy/pypy/blob/main/rpython/jit/metainterp/resume.py)
  numbers live boxes and virtuals for reconstruction or blackhole execution.
  Hot guard exits may acquire bridges. A prefix needs neither trace stitching
  nor a virtual heap. See [Tracing the Meta-Level](https://doi.org/10.1145/1565824.1565827).
* [CinderX](https://github.com/facebookincubator/cinderx/blob/main/cinderx/Jit/deopt.cpp)
  reifies localsplus and stack separately, materializes primitives, handles
  retained references and distinguishes the PC for periodic work. This
  motivates the empty-stack cut and a strict pre-commit ownership rule.
* [LuaJIT](https://github.com/LuaJIT/LuaJIT/blob/v2.1/src/lj_snap.c)
  snapshots modified slots and frame links, allowing a side trace or stack
  restore. [V8](https://github.com/v8/v8/blob/main/src/deoptimizer/deoptimizer.cc)
  translates optimized frames into output frames and defers materialization.
  Both depend on runtime-owned layouts and safepoints. Entry-only execution
  avoids OSR, patching machine frames and reconstructing inlined callers.
* CPython's [optimizer](https://github.com/python/cpython/blob/v3.14.0/Python/optimizer.c)
  links executor exits and invalidates dependent traces. Its
  [JIT](https://github.com/python/cpython/blob/v3.14.0/Python/jit.c)
  emits machine code from stencils. The VM and existing code generations
  suffice here. No executor registration or interpreter changes are needed.

Reviewed matching Python/ceval.c, frame headers and available bytecodes,
optimizer and JIT sources at these tags. None promises a portable continuation API.

| CPython source | Frame/evaluator distinction and policy |
|---|---|
| [3.11.11](https://github.com/python/cpython/blob/v3.11.11/Include/internal/pycore_frame.h) | f_func, prev_instr, PyObject slots and PEP 523 ownership. Keep existing dispatch. |
| [3.12.14](https://github.com/python/cpython/blob/v3.12.14/Python/ceval.c) | _PyEval_Vector pushes an owned frame, default evaluation loads prev_instr + 1. [Inline push](https://github.com/python/cpython/blob/v3.12.14/Include/internal/pycore_frame.h) is usable inside the current stack chunk. RESUME checks instrumentation and eval breaker. Restrict the experiment to this minor. |
| [3.13.5](https://github.com/python/cpython/blob/v3.13.5/Include/internal/pycore_frame.h) | f_executable and instr_ptr designate the next instruction. Re-prove entry and executor interaction before enabling. |
| [3.14.0](https://github.com/python/cpython/blob/v3.14.0/Include/internal/pycore_interpframe.h) | stackpointer and stack references require explicit ownership conversions. Disabled. |
| [3.15.0](https://github.com/python/cpython/blob/v3.15.0/Include/internal/pycore_interpframe.h) | Re-audit stack references, tagged values, instruction and iterator layouts independently. Disabled. |

## Admission census

[Stock cProfile plus separate diagnostic replay](../../benchmarks/competitive/results/partial/census.json.gz)
uses process CPU and the top 30 Python frames per case, excluding the driver.
Three passes after warmup. The 156 rows include 61 argument-type exclusions,
43 structural rejections, 16 unsupported operations, 12 call shapes, 8 backend
misses, 6 global binding failures, 3 exclusions, 3 cost declines, 3 unobserved
and one local/operand failure. None recorded Tier 3 hits. Tier 1 is separate.

Overlapping potential blockers in those rows were calls 133, attributes 105,
dynamic type evidence 65, allocation 58, control edges 109, exception tables
39, mutation 38, iterators/generators 38 and opcodes outside the frontend
set 99. These are bytecode features and observation flags, not independent
causes. See each row for actual admission reason, exclusive CPU, calls and
upper bound on completed scalar prefix work. Profiling overweights calls.

| Leading frame in each transaction | Self ms | Calls | Entry opportunity |
|---|---:|---:|---|
| chemicals region selector | 29.06 | 6000 | branches |
| SymPy dup_mul | 24.79 | 3312 | sequences |
| Packaging Version constructor | 22.47 | 2400 | receiver |
| eth-utils checksum generator | 19.65 | 24600 | suspension |
| NetworkX triangle generator expression | 16.89 | 4560 | suspension |
| Babel locale lookup | 14.77 | 9600 | receiver |
| Django escape | 12.18 | 4800 | objects |
| pyperformance nbody advance | 2.73 | 3 | loop |

The highest payoff under the proposed contract is the selector's callee
`chemicals.iapws.iapws97_region3_n` (11.36 ms, 6,000 calls). It has 155
operations before byte offset 984 of 1022, two float inputs, 13 stores and
one transition. No other row had more than four such operations. This is a
targeted region-N water-density sweep, not a random sample of applications.
The baseline with JIT disabled recorded zero hits. The lifter can recognize
the original math.exp binding, but the default compiler-free policy excludes
this straight-line whole function. Rebinding the call to arbitrary Python
also breaks complete lowering. Distinguish policy coverage from unsupported
semantics when interpreting a speedup.

## Prototype

On GIL CPython 3.12 with a matching native build, use
`epona.install(enable_partial_execution=True, enable_zig_jit=False)`.
The flag defaults off. Requires the IR VM and vectorcall mode. The native
screen accepts at most 4096 bytes with 1–8 positional arguments. It skips
inline caches and rejects control transfers and exception tables. Only
exact finite float inputs, float constants and ordered +, -, *, / are
admitted. Each assignment must produce a new arithmetic value in the next
unused slot. Aliases, parameter replacement, closures and suspension decline.
There is one exit immediately before LOAD_GLOBAL with the call NULL bit.
Normal global and builtin lookup, including dynamic dispatch, stays in Python.

`partial.py` uses the normalized frontend, existing CFG/SSA lifter,
optimizer and VM compiler. A synthetic tuple return exports up to 16 slots
without constructing a tuple. The core separately verifies the snapshot
opcode subset, return shape and output indices. Only this distinct capsule
has a raw-word output buffer. Ordinary VM tuples retain the eight-item
limit. The PIC holds the capsule. On attachment the hook independently
checks the PC, input count and sequential output map against the code object.
No application or library names enter the matcher.

Before execution the vectorcall path checks tracing, monitoring, headroom,
the interpreter evaluator, instrumentation version, pending work, exact
types and current stack space. No prefix load depends on a namespace.
The GIL remains held. A VM division failure restarts unmodified Python.
Boxing failure releases any owned floats and propagates the error. On
success the hook consumes a new function reference in _PyFrame_PushUnchecked,
retains arguments, transfers fresh floats, leaves remaining slots null and
sets prev_instr one code unit before the exit. CPython owns cleanup from
there. The return path never reads specialization state after the suffix.
Code replacement selects different code extras. Removal and reinstall use
the hook's existing generation scheme. No snapshots survive an invocation.

## Qualification

**Retain as an experiment.** One native-to-interpreter boundary works.
Water density improved in the default math configuration. A genuinely
unsupported call improved with selective interception. The complete-region
control and the default mpmath transaction still need work.

Linux x86-64 AMD EPYC 9V74, CPU 1 on a shared host, Python 3.12.14,
Zig 0.14.1 ReleaseFast baseline, runtime compiler disabled. All Epona
arms share that interpreter. Each block shuffles fresh workers. Process
wall includes startup, imports, installation, checks and shutdown. Warm
wall and process CPU time cover the timed call loop, including argument
selection. The harness checks first, each distinct point and last results
by digest. It also checks exception counts on late misses. These checks
sample outputs, not the complete sequence. No samples trimmed. Ratios
are medians of within-block control/candidate ratios. Brackets give 95%
percentile bootstrap intervals on paired medians, 3,000 draws. Different
column medians need not reproduce a paired ratio.

### Upstream water-density sweep

[11 blocks at 2980cdd](../../benchmarks/competitive/results/partial/final.jsonl.gz).
Each worker calls the unchanged chemicals 1.5.2
`iapws97_region3_rho` at 22.6 MPa and 649.00–649.05 K. All six points
route to region N. Each row reports medians. Admission includes 1,024 calls
after the first. The timed series has 240,000 calls.

| Engine | First µs | Admission ms | Warm ns/call | Warm CPU ms | Process ms | Peak KiB |
|---|---:|---:|---:|---:|---:|---:|
| Stock | 7.0 | 2.18 | 2184 | 522.9 | 634.6 | 32796 |
| b84fe90 | 13.5 | 2.06 | 2152 | 516.4 | 655.3 | 34784 |
| Flag off | 11.5 | 2.07 | 2121 | 506.4 | 644.3 | 34748 |
| Flag on | 19.1 | 9.20 | 1739 | 417.4 | 556.3 | 35584 |
| PyPy 3.11.17 | 15.0 | 9.02 | 121 | 29.0 | 198.8 | 85636 |
| Stock 3.14.10 | 8.0 | 2.36 | 2371 | 565.6 | 700.4 | 40884 |
| CinderX 2026.11.23.0 on 3.14.10 | 36.6 | 4.54 | 823 | 197.4 | 338.6 | 60108 |

Every enabled worker recorded 240,000 transitions, zero timed failures
and no other native hits. Both Epona controls had zero hits. Median
prefix preparation was 4.58 ms. Relative to stock the gain was 1.272×
[1.201, 1.322] warm and 1.168× [1.114, 1.238] process. Versus b84fe90
it was 1.216× and 1.165×, versus flag off 1.228× and 1.161×. The direct
leaf improved 1.667× warm versus stock. A [seven-block repeat after miss
backoff](../../benchmarks/competitive/results/partial/recheck.jsonl.gz)
gave 1.210× warm and 1.126× process versus stock with wider intervals,
and 1.241× [1.215, 1.272] warm versus off. Both alternative JITs were
faster on this workload. CinderX reported the measured function compiled
in every worker. PyPy was identified by executable, without trace counts.
Neither is a same-interpreter comparison to Epona.

### Genuine unsupported call

The library itself provides `chemicals.iapws.use_mpmath_backend()`.
With float T and P this leaves the prefix unchanged and selects mpmath's
Python exponential. The [2,000-call profile](../../benchmarks/competitive/results/partial/mp-profile.json.gz)
ranks the leaf fourth by exclusive Python CPU (5.98 ms). Admission
recorded zero hits and the whole lifter reported “callee exceeds
straight-line inlining budget”. The prefix does not inline the callee.
The benchmark invokes the unmodified region-N function directly. These
measurements concern float inputs with an mpmath suffix, not arbitrary
precision prefix arithmetic.

* [Nine blocks, 40,000 calls](../../benchmarks/competitive/results/partial/mp.jsonl.gz).
  With default interception, 40,000 transitions and no timed failures
  still gave **0.943×** stock warm, 0.923× process and 0.996× flag-off
  warm. Median warm time was 10.03 µs against stock 9.59, PyPy 4.02 and
  CinderX 18.16. The wrapper and other mpmath frames still encounter
  Epona admission. Optional gmpy2 2.3.2 gave 1.013× stock warm with a wide
  interval. The [exploratory runs](../../benchmarks/competitive/results/partial/mp-pilot.txt.gz)
  also show high call counts inside mpmath.
* Excluding the `mpmath` module prefix from Epona interception in **all**
  Epona arms keeps the target function in chemicals eligible. No change to
  the application or to the standard exclusion list ships. This isolated
  configuration gave 1.026× [1.008, 1.063] versus flag off warm in the
  first panel. Stock comparison 1.023× [0.912, 1.060].
* [15 longer blocks at 354c10f](../../benchmarks/competitive/results/partial/mpcheck.jsonl.gz)
  with the same exclusion gave **1.078× [1.026, 1.095] warm vs stock**,
  1.060× [0.989, 1.077] versus off and 1.016× [0.971, 1.059] against
  b84fe90. Paired CPU improvement versus off was 1.060× [1.015, 1.080].
  All 80,000 calls per worker transitioned. Enabled first call 72.5 µs,
  admission 17.91 ms including 5.00 ms preparation, warm 9.26 µs, peak
  38,452 KiB. Stock and enabled process medians were 947.8 and 925.0 ms,
  paired 1.031× [0.952, 1.066]. A process win is unproven.

### Transition economics and negative controls

[Initial uncoalesced pilot](../../benchmarks/competitive/results/partial/pilots.txt.gz)
was near parity. The legacy overflow allocator recycled 336 SSA registers
before copy coalescing could run. Keeping unique IDs through coloring
eliminated 137 loads and 13 stores, reducing the leaf VM program from 364
instructions to 214. The final allocation uses 33 cells. No new math
opcode or application recognizer was added.

[Detailed clocks](../../benchmarks/competitive/results/partial/detail.jsonl.gz)
on the leaf measured medians of 31 ns for guards plus input extraction,
509 ns VM and 90 ns to box 13 outputs and initialize the frame. The
remaining 175 ns includes driver, hook entry, timers, transfer, CPython
suffix and teardown. There is no separate dependency lookup required
inside this prefix. Repeated calls pay entry again. The dynamic one-output
control measured 30, 583, 39 and 122 ns respectively. These are grouped
costs. The [earlier timed series](../../benchmarks/competitive/results/partial/components.jsonl.gz)
overlapped another run and suffered scheduling interference. Retain it
separately. Detailed timers were off during qualification.

[Five-block size sweep](../../benchmarks/competitive/results/partial/size.jsonl.gz)
uses an opaque callback after a generated sum and division. At 60,000
calls eight operations declined, 16 was the smallest observed warm win
(204 to 189 ns), 32 took 321 to 233 ns and 155 took 1173 to 666 ns.
The first process median win among tested sizes was 96. No exact
universal break-even follows. The observed upstream saving around 440 ns
and preparation around 4.6 ms alone require roughly 10,500 future calls.
Cold imports and screening increase this requirement.

Admission requires at least 32 arithmetic operations and 1,024 calls
(or a higher configured threshold). The existing straight-line model
then projects at least 32,768 more calls. The prefix estimate discounts
specialized CPython arithmetic to 7 ns, charges 3.5 ns VM per operation,
2 ns per constant, 6 ns per output, 55 ns fixed plus standard unboxing
and guard costs. Preparation is estimated at 0.3 ms plus 30 µs per
operation. Reject nonpositive utility. This heuristic can still overpay
on short runs. It cannot determine future call counts.

[Seven-block failure controls](../../benchmarks/competitive/results/partial/misses.jsonl.gz)
initially paid 1829 ns per late zero divisor versus 1335 stock. After
16 consecutive data misses the hook now restores stock vectorcall for
that function. Success resets the count. Temporary interpreter conditions
do not contribute. In the repeat, late misses took 1292 ns versus 1356,
and integer rejection took 1256 ns versus 1297. Only 16 attempts ran
including checks outside the timed loop. Both fixed-work process ratios
remained below stock (0.906× and 0.905×). Alternating types recorded
30,000 transitions and 30,000 guard failures, 1.540× stock warm. A
function unhooked after a phase change can miss later profitable work.

The first unsupported dictionary-method control measured 0.951× b84fe90
warm and complete VM loop 1.005×. The [longer 21-block repeat](../../benchmarks/competitive/results/partial/controls.jsonl.gz)
with 4.5 million unsupported calls and 4,500 loop calls gave 0.994×
[0.921, 1.017] unsupported and 0.970× [0.929, 1.002] complete warm.
Process ratios were 0.989× and 0.996×. Every loop worker retained 4,500
hits and no transitions. The longer unsupported point estimate meets the
2% target. The uncertainty and roughly 3% complete-loop slowdown prevent
a general regression clearance. No default enablement or expansion to
loops, effects, further exits or cross-boundary object elimination.

## Verification and reproduction

[Verification logs and shell recipes](../../benchmarks/competitive/results/partial/verification.txt.gz)
include 306 tests passed on 3.12.14 with optional test dependencies and
64 focused tests under GCC address and undefined-behavior sanitizers on
the two C translation units. Zig, vendored C++ objects and the interpreter
were uninstrumented. Leak detection was off. The other four local builds
used the matching headers for 3.11.18, 3.13.18, 3.14.10 and 3.15.2 and
the shared abi3 core. They exercised native complete execution and an
unsupported call with the option supplied and the prefix entry absent.
These were Linux smokes, not wheel or cross-platform qualification.

[Tests](../../tests/test_partial_execution.py) cover 1,000 random input
pairs, signed zero, subnormals, infinities, NaNs, overflow, 600 random
program/input combinations with 1–16 outputs, reference counts, retained
frames, weakrefs, finalizers, rebinding, exception context, initialized
and missing locals, recursion, callback mutation, tracing, profiling,
monitoring, PC rejection and uninstall. Tests require actual transitions
and compare callback multiplicity, identities and exception ordering.
Integer inputs and float subclasses stay interpreted. No integer prefix,
mid-stack exception reconstruction, arbitrary suspension or native mutation
is claimed. No observed unexplained semantic difference. Private frame
internals still require a fresh audit on changes to the target interpreter.

Use two native builds from the same toolchain. Set BASE to the absolute
src directory of the built b84fe90 worktree. The experiment used
pyperformance 1.14.0, NetworkX 3.7, SymPy 1.14.0, Django 6.1.4, Babel
2.19.0, Packaging 26.4, eth-utils 6.0.0, chemicals 1.5.2, fluids 1.3.1
and mpmath 1.3.0. These are workload dependencies only. The two optional
competitor interpreters also need chemicals, fluids and mpmath. The gmp
case needs gmpy2 in a separate package directory. Run the following from
the repository root on an available CPU (default 1).

```sh
D=benchmarks/competitive
PYTHONPATH="$BASE" python "$D/partial_census.py" > census.json
PYTHONPATH="$BASE" python "$D/partial_census.py" --mp > mp-profile.json
python "$D/partial_pairs.py" --baseline "$BASE" --blocks 11 \
  --cp314 "$CINDER_PYTHON" --pypy "$PYPY" > applications.jsonl
python "$D/partial_pairs.py" --baseline "$BASE" --cases mp mp-excluded gmp \
  --gmpy-path "$GMPY_DIR" --cp314 "$CINDER_PYTHON" --pypy "$PYPY" > mp.jsonl
PARTIAL_REPEAT=2 python "$D/partial_pairs.py" --baseline "$BASE" \
  --cases mp-excluded --blocks 15 > mpcheck.jsonl
PARTIAL_REPEAT=3 python "$D/partial_pairs.py" --baseline "$BASE" \
  --cases unsupported complete --engines baseline off on --blocks 21 > controls.jsonl
python "$D/partial_pairs.py" --baseline "$BASE" --cases water mixed late reject \
  --blocks 7 > recheck.jsonl
python "$D/partial_pairs.py" --baseline "$BASE" --cases leaf callback \
  --engines timed --blocks 7 > detail.jsonl
python "$D/partial_summary.py" "$D"/results/partial/*.jsonl.gz
```

Use the current drivers with the 2980cdd runtime for the original
application and miss panels, 354c10f for the backoff repeat. The historical size pilot predates both the 32-operation
screen and final utility estimate. Its 8–192 operation samples are
diagnostic. The [profile replay](../../benchmarks/competitive/results/partial/mp-profile-repeat.json.gz)
also reproduces the rejected call. The first informal mpmath check used
15,000 direct calls per sample, stock 0.128958, 0.129426, 0.127732 seconds
and enabled 0.148105, 0.136464, 0.132898 seconds with 43,977 transitions.
It motivated the isolated module control.
