# Compiler-free VM execution efficiency

`perf/vm-efficiency` starts directly at the validated frontier commit `e533920`. Both earlier feasibility experiments remain on their separate branches. The eligible corpus covers integer and float arithmetic, recursion, fresh-list output and mutation, byte streams, boxed-sequence traversal, and the original pyperformance spectral norm and fannkuch functions. The polynomial and recurrence cases monitor existing mathematical kernels. JSON decode and DeltaBlue monitor unsupported workload overhead.

The profile distinguishes measured instruction mix from elapsed-time attribution. Sequential instruction fusion, register liveness, invariant guards and native composition are candidate mechanisms. The campaign selects one mechanism after establishing its share of dynamic work and the headroom shown by equivalent native kernels.
