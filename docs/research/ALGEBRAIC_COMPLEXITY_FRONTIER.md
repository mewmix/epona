# Algebraic complexity frontier

Automatically recover higher-level mathematical structure from ordinary Python bytecode and replace expensive computations with provably equivalent, lower-complexity algorithms.

## Admission standard

1. Recover the iteration domains, reduction and pure expression from the existing Tier 3 frontend. Require a complete region and verify the original control flow, bindings and capture slots.
2. State the algebraic identity and the Python conditions under which it holds. Bound every native intermediate. Reject unsupported values before any observable work.
3. Use the existing cost screen and native backends. Count validation, preparation, output materialization and cold dispatch as work. Retain faster complete substitutions.
4. Compare unchanged Python functions against stock and the previous implementation. Check actual native execution, scaling, small controls, exceptions and mutation between invocations.

## First admission finding

CPython 3.14 can store the generator code for an immediately consumed sum in constant slot zero. The prior screen and verifier assumed slot one. Both now allow either location, retaining the single-child limit, complete bytecode verification and local monitoring check. The three previously failing first-call tests on 3.14.10 now reach the precompiled kernels.
