# Compiler-free VM register coalescing

The prior instruction census measured 21.7–54.5% load/store dispatches in eligible VM workloads, including the unchanged pyperformance kernels. This checkpoint uses current `main` at `badc6e5` as the incremental comparator. The benchmark and workloads are the existing VM efficiency harness. [Prior instruction census](VM_EXECUTION_EFFICIENCY.md) · [Committed raw counts](../../benchmarks/competitive/results/vm-efficiency-instructions.json.gz)

## Allocation and preconditions

The compiler builds def-use lists over reachable typed CFG blocks, including conditional iteration operands and return uses. An eligible local slot can share a frame cell with a load only when every use is later in the same block and occurs before, or reads in, the next write. The allocator treats a forwarded write at its new position as a write for this analysis. A store with a single-use adjacent producer can share the producer's destination when that instruction reads its inputs before writing its result and writes an unconditional scalar result. Implicitly updated iterator slots are excluded from these aliases.

Copy propagation handles a slot with one definition and only subsequent block-local loads. It holds the source snapshot live to the end of its last replacement use. Parameters and slots with implicit readers or writers are excluded. Cross-edge values and conditional definitions keep distinct temporary cells. A linear scan colors block-local intervals with a common temporary pool. Intervals that meet at an instruction interfere unless the explicit producer-forwarding rule applies. The baseline allocator is retained for programs outside these preconditions or frame capacity.

The shared frame gives slots a reserved prefix and retains the existing physical operand bounds and opcode verification. The native capsule factory checks that the register allocation covers the slot prefix. Native instructions still execute in the same order apart from proven copies. Results and snapshots occupy raw 64-bit cells, while sequence ownership and Python references remain in the existing VM boundary code. The exact arithmetic checks, restart on deoptimization, call ABI, and instruction formats remain in force. [Offline interference queries](../../benchmarks/competitive/results/vm-coalescing-proof.json)

## Results

Seven randomized interleaved fresh-process blocks ran with CPython 3.12.14 on Linux x86-64. Both Epona configurations disable Zig JIT. The same-source control selects the existing separate-slot lowering with the candidate native library. PyPy 8.0.1 is an interpreter comparator with its JIT active. The output checks are the existing benchmark's CPython bitwise checks and its specified tolerance for PyPy's version-dependent float sum. [Paired timing, CPU, cold, process, RSS and native coverage samples](../../benchmarks/competitive/results/vm-coalescing-forwarding.json.gz)

| Workload | Warm vs current Epona | Warm vs separate slots | Complete process vs current Epona |
| --- | ---: | ---: | ---: |
| fannkuch(8) | 1.33× | 1.23× | 1.07× |
| fannkuch(9) | 1.25× | 1.15× | 0.93× |
| spectral norm | 1.10× | 1.17× | 1.07× |
| Sieve | 2.00× | 1.88× | 1.26× |
| FNV | 1.52× | 1.30× | 1.02× |
| Streamed integer division | 1.40× | 1.31× | 1.06× |
| Repeated-record JSON control | 1.01× | 0.91× | 0.98× |
| DeltaBlue control | 1.02× | 0.93× | 1.09× |

The paired geometric mean across all ten VM cases is **1.337×** versus current Epona and **1.298×** against the same-source separate-slot control. Native hit counts remain comparable, including 20,800 warm spectral norm hits. Peak median RSS matched current Epona on the JSON and DeltaBlue controls and was 4–40 KiB higher on the three pyperformance numeric cases. The full process result on fannkuch(9) and the noisy controls limit the release claim to warm VM acceleration on this host.

The diagnostic build counted 31,200 load/store dispatches in spectral norm, down from the committed 26% load/store share. Seven workloads had fewer than 6 remaining load/store dispatches in one measured native call and spectral norm's two matrix kernels remained native. The first contiguous allocation and the interval-only follow-up reached 1.270× and 1.250× against current Epona. Forwarding through block-local slots removed the additional copies. [Initial timing](../../benchmarks/competitive/results/vm-coalescing-first.json.gz) · [Interval-only timing](../../benchmarks/competitive/results/vm-coalescing-intervals.json.gz) · [Final opcode counts](../../benchmarks/competitive/results/vm-coalescing-instructions.json.gz)

## Decision

**Accept on the research branch.** The compiler-free candidate meets the 1.30× incremental warm geomean target against current Epona and accelerates the two unrelated pyperformance computations. The existing differential suite, an explicit snapshot/swap/overflow test, the VM verifier's shared-prefix rejection check, ASan and UBSan on the C bridge, and Zig runtime safety checks passed on Linux CPython 3.12. The local clean-wheel installation ran the VM tests with an empty executable path and no Zig installation. The release gates are ready for independent qualification through the existing workflow.

To reproduce, build current main and the candidate using the project's native build. Pass `stock=PYTHON`, `frontier=PYTHON,MAIN_SRC`, `separate=PYTHON,CANDIDATE_SRC`, and `candidate=PYTHON,CANDIDATE_SRC` as `--engine` arguments to `benchmarks/competitive/vm_efficiency/bench.py`. Use seven samples and the default corpus. Add `pypy=PYPY` for the interpreter comparison. The existing `count_instructions.py` can build and measure the opcode-counting variant separately; `coalescing_proof.py` uses Z3 strictly offline.
