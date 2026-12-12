# Algebraic complexity frontier

Automatically recover higher-level mathematical structure from ordinary Python bytecode and replace expensive computations with provably equivalent, lower-complexity algorithms.

## Admission standard

1. Recover the iteration domains, reduction and pure expression from the existing Tier 3 frontend. Require a complete region and verify the original control flow, bindings and capture slots.
2. State the algebraic identity and the Python conditions under which it holds. Bound every native intermediate. Reject unsupported values before any observable work.
3. Use the existing cost screen and native backends. Count validation, preparation, output materialization and cold dispatch as work. Retain faster complete substitutions.
4. Compare unchanged Python functions against stock and the previous implementation. Check actual native execution, scaling, small controls, exceptions and mutation between invocations.

## First admission finding

CPython 3.14 can store the generator code for an immediately consumed sum in constant slot zero. The prior screen and verifier assumed slot one. Both now allow either location, retaining the single-child limit, complete bytecode verification and local monitoring check. The three previously failing first-call tests on 3.14.10 now reach the precompiled kernels.

## First transformation — pairwise polynomial sums

Given n inner values and m outer queries, a squared-error projection usually visits n × m pairs.

```python
def scores(values, centers):
    return [sum((v - q) ** 2 for v in values) for q in centers]
```

The [existing aggregation matcher](../../src/epona/tier3/aggregation.py) interprets at most 24 normalized term instructions over the integer basis `(1, v, q, v², vq, q²)`. Each stack entry carries its six coefficients and a structural witness. Loads introduce basis vectors, addition and subtraction act componentwise and multiplication convolves degrees. Squaring uses the same multiplication proof. A degree above two or a coefficient outside signed 64 bits at any operation declines the plan. Arithmetic cancellation back to a simple sum or product selects the original cheaper kernel.

For coefficients (a, b, c, d, e, f), define S = Σv and T = Σv². Distributivity over integers gives

```text
Σᵥ (a + bv + cq + dv² + evq + fq²)
    = (na + bS + dT) + (nc + eS)q + nfq².
```

For the example, both the squared difference and its expanded spelling yield (0, 0, 0, 1, −2, 1). The result is T − 2Sq + nq². The Zig projection reuses SIMD for S, skips T when d is zero and evaluates the remaining polynomial once per query. An explicit nested reduction into a single total accumulates those projections without allocating a list. The algorithm performs O(n + m) arithmetic after bounded recognition, using the existing O(n + m) invocation-local snapshot. The list path preserves order and duplicate queries.

The full caller and optional generator must match the reconstructed function including control flow, locals, captures and cleanup. No Python code from the witness executes. Only verified zero-seeded sums over two exact lists or tuples of exact signed 64-bit integers qualify. Variable exponents, division, arbitrary calls, mutation and filtered quadratic sums are outside the proof. Empty, small or oversized domains follow the existing cost guards. Current inputs are validated again before arithmetic. A late miss lets CPython run the original function, including callbacks and exceptions. No result depends on a prior invocation.

The snapshot bounds n + m by 2¹⁸, hence nm ≤ 2³⁴. The magnitude of each input and coefficient is at most 2⁶³. Each per-item square fits signed 128 bits. The existing first moment fits signed 128 bits, and the second moment, projection and accumulated total use signed 256 bits. The absolute sum of the six expanded contributions is bounded by 6 × 2²²³, below 2²⁵⁵. The same bound covers partial Horner evaluations. Results use the existing wide Python integer boxer. Floats, booleans, subclasses and larger integers stay in Python.
