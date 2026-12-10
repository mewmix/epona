# Epona — Mathematical Frontier Campaign Handoff

**Branch:** `perf/mathematical-frontier` (do **not** merge to `main` without explicit authorization; do **not** force-push; commit validated checkpoints with `[skip ci]`).
**Milestone achieved:** Unchanged, substantial real-world Python applications running **≥2× faster than stock CPython** with **zero source modifications** and **zero external compiler**, qualified across CPython 3.11–3.15 GIL builds.

---

## 1. Completed & Pushed Checkpoints on `perf/mathematical-frontier`

| Checkpoint | Commit | Priority | Headline Verified Result (Compiler-Free, CPython 3.12.16) |
| --- | --- | --- | --- |
| Baseline + Math Frontier | `e3d93dc`..`c64c64b` | Setup / P1.3 | Affine range sum `O(1)` (210 ns), Euclidean floor sum (`62,152×`), competitive baseline exposing 11.44× JSON tax & 2.13× Ethereum tax |
| **Checkpoint 1** | `93aa314` | **P0.1** | Selective vectorcall + zero-alloc C screening: JSON tax `11.44× → 1.01×` (re-verified `1.02×`), Ethereum unsupported tax `2.13× → 1.006×` |
| **Checkpoint 2** | `d6785bf` | **P0.2** | 22-workload time-weighted application census (`benchmarks/competitive/app_census.py`, `results/p0-2-application-census.json`) |
| **Checkpoint 3** | `e4e7463` | **P0.3 / P1.1** | Call-1 C structural matcher (`native/fast_kernel_match.h`), compact-int sum, direct C-ABI affine capsules |
| **Checkpoint 4** | `3b8d7b7` | **Eth / Real App** | Pure-Zig Keccak-256, EIP-55, Yellow Paper RLP, generalized EVM ABI codec + Ape `id(abi)` weakref cache: **11.12× geomean** across all 7 unchanged Ethereum workloads (up to 38.23×), 0 fallbacks, 0 imports when unused |
| **Checkpoint 5** | `c424b0d` | **P1.2 / P1.3 / P1.4** | Compiler-free threaded Zig Typed-IR VM (`1.97×–6.56×`), Faulhaber degree-2/3 poly sums (`135,851×`), `O(log n)` 2-state recurrences (`14,299×`), native-resident `u256` Montgomery `WideModRing` (`7.6×–24.9×`) |
| **Checkpoint 6A** | `243ef82` | **VM Hardening** | Strict per-instruction bytecode verifier (`validate_vm_program`), large-frame recursion depth cap (`128`), active register zero-init, runtime seq/fresh handle bounds checks, 12 malformed-bytecode negative tests |
| **Checkpoint 6B** | `7a65406` | **Real Apps** | Zig SIMD HTML escape (`HtmlEscaper` + direct C-ABI capsule for pre-compiled templates) + Zig unboxed CSR graph kernels: **NetworkX 24.69×**, **Jinja2 1.77×**, **Django 1.43×**; unsupported apps stay within P0.1 ceiling (`sqlalchemy` 0.99×, `sympy` 0.98×, `black` 1.00×, `pygments` 1.01×) |
| **Checkpoint 6C** | `f002e93` | **pyperformance / IR VM** | Heterogeneous 2-tuple `(i64, list/tuple)` PIC + `eval_A` leaf inlining + fresh-list `list(range)` / slicing / `pop` / `insert` + zero-alloc `OP_FLIST_ALIAS`: unmodified `pyperformance` **`spectral_norm` 4.19×** (99.20% coverage), **`fannkuch(8)` 5.86×**, **`fannkuch(9)` 6.25×** |
| **Checkpoint 7** | *(current commit)* | **Qualification & Sync** | ASan+UBSan verification of `_epona_hook`, P0.1 JSON & Ethereum regression checks, full docs/architecture/ledger/handoff sync |

---

## 2. Architecture Map (Key Files)

- **Native Core (`_epona_core.abi3.so`, `Py_LIMITED_API 0x030B0000`):**
  - `native/core_entry.zig` — root Zig aggregation unit.
  - `native/module_core.c` — Limited-API C glue, `validate_vm_program()`, `WideModRing`, `HtmlEscaper`, CSR graph builder, direct C-ABI capsule factories.
  - `native/ir_vm.zig` — Zig 0.14 labeled-switch threaded register VM (`VmInst`, `VmProgram`, small 32/16 & large 256/64 frames, checked `i64`, `f64`, `math.*`, sequences, fresh lists w/ range/copy/rev-prefix/pop/insert, `TUPLE2` unpack, bounded self-recursion).
  - `native/math_wide.zig` — Faulhaber `i256` poly sums, `O(log n)` 2×2 matrix recurrences, 4-limb CIOS Montgomery `u256` (`WideModRing`), binary extended GCD, Stein GCD, Newton `isqrt`.
  - `native/eth_kernels.zig` — Keccak-256, EIP-55 checksum, canonical RLP, static/dynamic EVM ABI codec.
  - `native/text_kernels.zig` — 16-byte SIMD UTF-8 HTML escape (MarkupSafe & Django modes, zero-copy fast path).
  - `native/graph_kernels.zig` — Brandes unweighted betweenness centrality, oriented-DAG triangle counting, binary-heap weighted Dijkstra.
- **Frame Hook (`_epona_hook`, version-specific CPython 3.11–3.15):**
  - `native/eval_hook.c` — selective vectorcall (`PyFunction_Watch` 3.12+), PEP 523 fallback (3.11), PIC with `ELEM_KIND_TUP2_*`, fine-grained dict/type/closure-cell guards, `py_attach_native_capsule`.
  - `native/py_frame_adapter.h` — CPython 3.11–3.15 compatibility macros, zero-alloc `epona_code_static_screen`, supported opcode/attr bitmaps.
  - `native/fast_kernel_match.h` — Call-1 zero-import C bytecode structural matcher.
- **Python Runtime (`src/epona/`):**
  - `__init__.py` — `AcceleratorRuntime.install()` (installs Tier 3 hook before Tier 1 so Tier 1 direct C-ABI capsules persist).
  - `tier1/{eth_hooks,app_hooks,builtin_kernels,registry}.py` — zero-import lazy post-import hooks (Eth, MarkupSafe/Jinja2, Django, NetworkX).
  - `tier3/{bytecode_frontend,types,lifter,optimizer,kernel_matcher,vm_compiler,pipeline}.py` — 3.11–3.15 bytecode lifter (incl. 3.14+ constant `slice(None,None,None)`), definite-assignment verifier, leaf inlining, math matchers, and compiler-free IR VM lowerer.

---

## 3. Environments, Build & Verification

| Environment | Purpose |
| --- | --- |
| `.venv` | Primary CPython 3.12.16 (`ziglang` 0.14.1, `pytest`, `hypothesis`) |
| `/tmp/epona-eth-venv` | 104 pinned Ethereum packages (`eth-ape`, `web3`, `eth-abi`, `rlp`, `eth-utils`, `eth-account`) |
| `/tmp/epona-apps-venv` | `django`, `jinja2`, `markupsafe`, `sympy`, `networkx`, `black`, `pygments`, `sqlalchemy`, `pyperformance` |
| `/tmp/epona-py3.{11,13,14,15}` | Bare CPython interpreters for 5-version ABI3 + hook qualification (`PYTHONPATH=src`) |

**Build:** `.venv/bin/python native/build_native.py` (remove leftover `_epona_hook.cpython-31{1,3,4,5}*.so` after cross-version runs and rebuild for 3.12).
**Hardware counters note:** `perf` returns `EPERM` in this container; use software timing, `cProfile`, and disassembly.

---

## 4. Rejected Experiments & Known Limitations

- **Rejected (P0.1):** Cold-import-only optimization failed; selective vectorcall + C screening solved it.
- **Rejected (P1.2):** Single-call Limited-API wrappers for `wide_gcd` (0.75×) and `wide_isqrt` (0.20×) lose to CPython's internal C `math.gcd`/`math.isqrt` (~1.5 µs conversion). Keep wide arithmetic native-resident (`WideModRing`).
- **Known limitation:** Standalone `zig test native/math_wide.zig` fails to link due to CPython symbols via `kernels.zig` (tested via Python + Hypothesis instead). `zig test` passes directly on `native/core_simd.zig`, `native/text_kernels.zig`, and `native/graph_kernels.zig`.

---

## 5. Follow-Up Opportunities (Next Campaign / Pre-Merge)

1. **Multi-OS CI wheel matrix verification**: Trigger manual workflow CI on `perf/mathematical-frontier` to qualify Windows MSVC, macOS arm64/x86_64, and Linux wheels across CPython 3.11–3.15 before any PR to `main`.
2. **Additional `pyperformance` targets (`nbody`, `float`)**:
   - `nbody.advance`: support default-arg vectorcall forwarding (`bodies=SYSTEM, pairs=PAIRS`) and nested tuple-of-mutable-3-float-list mutation in IR VM.
   - `float`: guarded `__slots__` instance attribute access (`Point.x/y/z`) in IR VM.
3. **Cold first-VM-compile latency (~45 ms)**: Defer heavy imports inside `lifter.py` / `optimizer.py` / `vm_compiler.py` (or pre-warm on a single tiny stub) so first non-Call-1 VM compilation drops below 10 ms.
4. **P1.1 Boundary gap & P1.3 extensions**: Trim remaining ~112 ns guard/unbox/box overhead on structural kernels, explore native-to-native composition, prefix sums, sliding windows, and geometric progressions.
5. **P2 (evidence-driven only)**: SIMD decimal formatting / exact parsing / polyhedral loop transforms where application profiles justify it.
