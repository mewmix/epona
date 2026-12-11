# Guarded scalar evolution

The reusable pass runs in the research VM worker after the existing IR optimizer. It uses the same typed IR, checked i64 arithmetic, deopt replay and shared-frame allocator as `a6dd113`. The earlier triangular-only pass remains the historical comparator. The new pass inspects the CFG and typed operations and has no function-name or source-file recognition.

## Newton differences

The matcher requires a single-entry loop with one guarded latch and an unambiguous i64 induction value. It handles constant positive and negative `range` strides and the existing zero-seeded `enumerate` form. It normalizes a bounded sparse polynomial over the induction value and proven invariant scalar slots. Supported operations include checked addition, subtraction, multiplication, small integer powers and floor division by a positive literal when a bounded residue test proves divisibility for every integer input. This last guard allows integer-valued polynomials with rational coefficients, including the triangular expression.

For a degree-`d` polynomial and stride `h`, the forward difference `Δ_h P(x)=P(x+h)-P(x)` has degree at most `d−1`. Expanding monomials by the binomial identity derives initial values and differences. The latch applies `D[j]←D[j]+D[j+1]` to the prior snapshot, and the degree-`d` difference is invariant. Equivalent polynomials share state. The two cubic values separated by seven in the fixture use four mutable slots total, sharing the first and second differences. Independent degree-zero expressions are hoisted only when their leaves are already defined and unmodified in the loop, and their operations are pure checked integer IR. Initialization executes only for a nonempty trip domain. Empty loops replay in CPython to preserve an untouched accumulator's identity. Checked overflow in a new evaluation or update replays the original code.

## Affine and geometric loops

A complete side-effect-free range loop can update `x←ax+b` with loop-invariant coefficients. An optional second slot may accumulate the old value of `x` before the recurrence advances. The power state represents `x′=ax+b` and `s′=s+cx+d`. Squaring maps it to `(a², ab+b, ca+c, cb+2d)`. Starting with `c=1,d=0` accumulates a geometric or affine progression without division by the ratio minus one. A binary-power CFG applies selected powers directly to the initial state, replacing the linear loop with logarithmically many checked IR operations. Exact trip counts use the original range predicate and the sign of the constant stride. Unsupported effects, unknown recurrence updates and overflow keep the Python result through fallback.

Offline symbolic proofs cover arbitrary cubic coefficients and stride, the fourth difference vanishing, and the affine and augmented square identities. The 876 differential inputs cover positive/negative strides, shared cubic states, degree-zero hoisting, empty-range identity, negative ratios, arbitrary-precision fallback, and intermediate overflow. The same tests passed against the ASan/UBSan and Zig Debug build.

## Performance decision

The existing VM harness sampled unchanged spectral norm and three diagnostic loops. Stock and compiler-free coalesced VM workers are the controls. The affine and geometric inputs are intentionally on a non-overflowing path so the asymptotic effect is visible. These diagnostics demonstrate the transform and do not establish real application exposure for recurrence powering. [Paired timing, process, RSS, parity and native hits](../../benchmarks/competitive/results/newton-generalized.json.gz)

| Workload | Coalesced warm ms | Generalized warm ms | Paired warm gain | Paired process gain |
| --- | ---: | ---: | ---: | ---: |
| Unchanged spectral norm | 33.90 | 23.30 | 1.44× | 1.16× |
| Shared cubic differences | 0.537 | 0.433 | 1.14× | 0.94× |
| Affine state, 200,000 trips | 2.46 | 0.00046 | 4,923× | 1.38× |
| Progression accumulation, 200,000 trips | 2.57 | 0.00060 | 4,136× | 1.30× |

The sub-microsecond diagnostics include the warm VM call boundary and should be read as crossover evidence. The cubic diagnostic lost complete-process time even though its per-call cost fell. Earlier paired spectral norm samples gave a 1.30× warm gain, illustrating sample variation on this host. [Earlier paired pass](../../benchmarks/competitive/results/newton-generalized-initial.json.gz)

**Keep as a research IR pass.** It demonstrates a reusable replacement for the triangular-only experiment and bounded logarithmic recurrence lowering. The measured production exposure remains limited to spectral norm. Enable it under the existing harness with `--engine newton=PYTHON,PACKAGE_SRC`. The offline proof and differential qualification are in `evolution_contracts.py`.

## Runtime integration

Set `epona.install(enable_scalar_evolution=True)` to run this pass during ordinary Tier 3 optimization. The compiler emits transformed regions through the checked precompiled VM, including when the optional Zig JIT is available. The experimental manifest namespace prevents a pre-existing disk hit from bypassing this pass. The default optimizer and native dispatch path are exercised with the flag off.

The focused runtime comparison used five paired blocks with the existing VM instructions, comparing flag-off Epona, the research injection path and the integrated flag. Warm spectral norm improved **1.46×** over flag-off Epona and **1.05×** over the research injection. The shared cubic diagnostic improved **1.26×** over flag-off and was within 2% of research. The affine and geometric diagnostics retained their logarithmic behavior. FNV, which did not match, was within 3% of flag-off warm time. Cold compilation on the two small recurrence diagnostics increased from roughly 3 ms with direct research injection to 13 ms on the normal path, which includes the first lazy import of the optimizer. Spectral norm recorded 10.23 ms versus 7.17 ms. This cold cost and the diagnostic-only recurrence exposure support leaving the flag off by default. [Paired warm, cold and process results](../../benchmarks/competitive/results/integration-scalar.json.gz)
