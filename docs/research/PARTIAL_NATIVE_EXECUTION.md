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
