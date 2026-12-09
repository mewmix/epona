# Epona — Mathematical Frontier Campaign Handoff

**Branch:** `perf/mathematical-frontier` (do **not** merge to `main`, do **not** force-push, commit validated checkpoints with `[skip ci]`).
**Target milestone:** Run unchanged, substantial Python applications ≥2× faster than stock CPython with **zero source modifications** and **zero external compiler**, across CPython 3.11–3.15 GIL builds (Linux/macOS/Windows MSVC).

---

## 1. Completed Checkpoints on `perf/mathematical-frontier`

| Checkpoint | Commit | Priority | Headline Result |
| --- | --- | --- | --- |
| Baseline + Math Frontier | `e3d93dc`..`c64c64b` | Setup / P1.3 | Affine range sum `O(1)` (`62,152×` floor-sum), competitive baseline exposing 11.44× JSON tax & 2.13× Ethereum tax |
| **Checkpoint 1** | `93aa314` | **P0.1** | Selective vectorcall + zero-alloc C bytecode screening: JSON tax `11.44× → 1.01×`, Ethereum unsupported tax `2.13× → 1.006×` |
| **Checkpoint 2** | `d6785bf` | **P0.2** | 22-workload time-weighted application census (`benchmarks/competitive/app_census.py`, `results/p0-2-application-census.json`) |
| **Checkpoint 3** | `e4e7463` | **P0.3 / P1.1** | Call-1 C structural matcher (`native/fast_kernel_match.h`), compact-int sum, direct C-ABI affine capsules |
| **Checkpoint 4** | `3b8d7b7` | **Eth / Real App** | Pure-Zig Keccak-256, EIP-55, Yellow Paper RLP, generalized EVM ABI codec + Ape `id(abi)` weakref cache: **11.12× geometric mean** across all 7 unchanged Ethereum workloads (up to 38.23×), 0 fallbacks, 0 imports when unused |
| **Checkpoint 5** | *(current commit)* | **P1.2 / P1.3 / P1.4** | Compiler-free threaded Zig Typed-IR VM (`1.97×–6.56×` on loops/recursion/bytes), Faulhaber degree-2/3 poly sums (`135,851×`), `O(log n)` 2-state recurrences (`14,299×`), native-resident `u256` Montgomery `WideModRing` (`7.6×–24.9×`) |

---

## 2. Architecture Map (Key Campaign Files)

- **Native Core (`_epona_core.abi3.so`, `Py_LIMITED_API 0x030B0000`):**
  - `native/core_entry.zig` — root Zig exports aggregating SIMD, schema, Ethereum, math, and IR VM modules.
  - `native/module_core.c` — Limited-API C glue, `WideModRing` type, direct C-ABI capsule factories (`make_affine_kernel`, `make_poly_kernel`, `make_recurrence_kernel`, `make_vm_kernel`).
  - `native/eth_kernels.zig` — Keccak-256, EIP-55 checksum, canonical RLP, static/dynamic EVM ABI codec.
  - `native/ir_vm.zig` — Zig 0.14 labeled-switch threaded register VM (`VmInst`, `VmProgram`, small 32/16 & large 256/64 frames, checked `i64`, `f64`, `math.*`, sequences, fresh lists, bounded self-recursion).
  - `native/math_wide.zig` — Faulhaber `i256` poly sums, `O(log n)` 2×2 matrix recurrences, 4-limb CIOS Montgomery `u256` (`WideModRing`), binary extended GCD, Stein GCD, Newton `isqrt`.
- **Frame Hook (`_epona_hook`, version-specific CPython 3.11–3.15):**
  - `native/eval_hook.c` — PEP 523 selective vectorcall, zero-alloc screening (including `epona_code_may_self_recurse`), PIC, dictionary/type/closure-cell invalidation, `py_attach_native_capsule`.
  - `native/fast_kernel_match.h` — Call-1 zero-import C bytecode structural matcher (handles 3.13 `END_FOR` + `POP_TOP`).
- **Python Runtime (`src/epona/`):**
  - `tier1/eth_hooks.py`, `tier1/registry.py` — zero-import lazy post-import Tier 1 hooks.
  - `tier3/lifter.py` — 3.11–3.15 bytecode lifter (constant tuple unpacking, forward must-be-initialized definite-assignment CFG check).
  - `tier3/kernel_matcher.py` — affine, floor-sum, Faulhaber polynomial, and 2-state recurrence matchers.
  - `tier3/vm_compiler.py` — lowers `IRFunction` to `VmInst` bytecode + constant pool in 0.5–1.5 ms.
  - `tier3/pipeline.py` — Fast Path 1b compiler-free VM attachment (`tier="tier3-vm"`).

---

## 3. Environments, Build & Verification

| Environment | Purpose |
| --- | --- |
| `.venv` | Primary CPython 3.12.16 with `ziglang` 0.14.1, `pytest`, `hypothesis` |
| `/tmp/epona-eth-venv` | 104 pinned Ethereum packages (`eth-ape`, `web3`, `eth-abi`, `rlp`, `eth-utils`, `eth-account`) |
| `/tmp/epona-apps-venv` | `django`, `jinja2`, `markupsafe`, `sympy`, `networkx`, `black`, `pygments`, `sqlalchemy`, `pyperformance` |
| `/tmp/epona-py3.{11,13,14,15}` | Bare CPython interpreters for 5-version ABI3 + hook qualification (run with `PYTHONPATH=src`) |

**Build:** `.venv/bin/python native/build_native.py` (always delete leftover `_epona_hook.cpython-31{1,3,4,5}*.so` after cross-version tests and rebuild for 3.12).
**Hardware counters note:** `perf` returns `EPERM` in this container; use software timing, `cProfile`, and disassembly.

---

## 4. Rejected Experiments & Known Limitations

- **Rejected (P0.1):** Cold-import-only optimization failed to eliminate PEP 523 overhead; selective vectorcall + C screening solved it.
- **Rejected (P1.2):** Single-call Limited-API wrappers for `wide_gcd` (0.75×) and `wide_isqrt` (0.20×) lose to CPython's internal C `math.gcd`/`math.isqrt` because Limited-API `PyLong` limb conversion costs ~1.5 µs. Do **not** hook `math.gcd`/`math.isqrt` per-call; use native-resident `WideModRing` or multi-op regions instead.
- **Known limitation:** Standalone `zig test native/math_wide.zig` fails to link because `kernels.zig` references CPython symbols; keep pure-math unit tests either in a Python-free Zig module or driven via Python tests.

---

## 5. Immediate Next Priorities

1. **VM Hardening (before broadening IR VM scope):**
   - Add per-instruction bytecode operand/bounds verification in `py_make_vm_kernel` (regs `< nregs`, slots `< nslots`, jump targets `< code_len`, const idx `< consts_len`, fresh-list id `< nfresh`, call-arg idx `< 8`, trailing `OP_DEOPT` check).
   - Cap or heap-allocate large-frame VM recursion (currently 256+64 `u64` × depth 400 ≈ 1 MB C stack, risky on Windows/worker threads).
   - Reduce cold first-VM-compile import cost (~45 ms) and respect profitability admission cleanly.
2. **Checkpoint 6 — Broad Real-World Application Acceleration (P1.4):**
   - **Jinja2 & Django (`markupsafe.escape` / `django.utils.html.escape`):** Zig SIMD HTML escape (`& < > " '`) + direct `Markup`/`SafeString` construction (targets 66% of `jinja2_render` and 33% of `django_template`).
   - **NetworkX (`betweenness_centrality`, `triangles`, Dijkstra):** Guarded Zig/C graph kernels over `nx.Graph` dict adjacency (targets >92% of `networkx_graph`).
   - **pyperformance (`spectral_norm`, `nbody`, `fannkuch`, `float`):** Extend IR VM + lifter for `(i, u)` tuple unpacking (`OP_UNPACK_TUP2` already scaffolded in `ir_vm.zig`), leaf inlining, nested list/tuple unpacking, list slice/pop/insert, and guarded `__slots__` attributes.
3. **P1.1 Boundary Gap & P1.3 Extensions:** Reduce remaining ~112 ns guard/unbox/box cost on structural kernels; native-to-native composition; prefix sums / sliding windows / geometric progressions.
4. **P2 (evidence-driven only):** SIMD decimal formatting / exact parsing / polyhedral loop transforms / verified guard elimination where application profiles justify it.
