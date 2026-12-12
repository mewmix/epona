# Supported Operations & Compatibility Matrix

## Runtime & Platform Compatibility

All listed wheel combinations target **ordinary GIL-enabled CPython** (`cp311`–`cp315`) and are qualified by native builds, installed-wheel compiler-free smoke tests (`tests/wheel_smoke.py`), and structural native-hit verification. Full JIT suites are separate from per-wheel smoke qualification; see the [portability campaign](PORTABILITY_PLAN.md) for tested interpreter/platform configurations. The JIT column below describes runtime capability, not a claim that every wheel ran a full JIT suite.

| Component | CPython 3.11 | CPython 3.12 | CPython 3.13 | CPython 3.14 | CPython 3.15 | Zig Compiler Needed at Runtime? |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| `_epona_core` (Tier 1 + Tier 2, `Py_LIMITED_API 0x030B0000`, `abi3audit`: 0 violations) | Verified | Verified | Verified | Verified | Verified | **No** (precompiled) |
| `_epona_hook` (Tier 3 PEP 523 Hook via `native/py_frame_adapter.h`) | Verified | Verified | Verified | Verified | Verified | Only on Tier 3 JIT cold cache miss |
| Tier 3 Version-Aware Bytecode Frontend (`bytecode_frontend.py`) | Verified | Verified | Verified | Verified | Verified | Only on Tier 3 JIT cold cache miss |
| Tier 3 Precompiled Structural Kernels (zero-JIT) | Verified | Verified | Verified | Verified | Verified | **No** |
| Tier 3 Disk Cache (Warm Load, version/ABI-isolated `manifest-3`) | Verified | Verified | Verified | Verified | Verified | **No** (loads cached `.so`/`.dylib`/`.dll`) |

### Qualified Wheel & OS Matrix (40 wheels per `main` release)

| OS / Libc | Architecture | CPython Versions (GIL-enabled) | Wheel Tag Family | Tier 1/2 + Tier 3 Hook | Tier 3 Zig JIT |
| --- | --- | --- | --- | :---: | :---: |
| Linux (glibc) | `x86_64`, `aarch64` | 3.11, 3.12, 3.13, 3.14, 3.15 | `manylinux_2_28` | Verified | Supported (`ziglang==0.14.1`) |
| Linux (musl) | `x86_64`, `aarch64` | 3.11, 3.12, 3.13, 3.14, 3.15 | `musllinux_1_2` | Verified | Supported (`ziglang==0.14.1`) |
| macOS | `x86_64` (Intel), `arm64` (Apple Silicon) | 3.11, 3.12, 3.13, 3.14, 3.15 | `macosx` | Verified | Supported (`ziglang==0.14.1`) |
| Windows | `AMD64`, `ARM64` | 3.11, 3.12, 3.13, 3.14, 3.15 | `win_amd64`, `win_arm64` | Verified | Supported (libc-free DLL; full suite verified on Windows x64 CPython 3.12 and 3.14) |

### Explicitly Unsupported Targets

- **Free-threaded CPython (`Py_GIL_DISABLED`, `cp314t` / `cp315t`)**: Explicitly rejected at build time (`native/build_native.py`, `#ifdef Py_GIL_DISABLED`) and excluded from wheel publication (`CIBW_SKIP: 'cp3*t-*'`) until per-interpreter ownership, synchronization, and concurrent mutation safety are separately qualified.
- **Subinterpreters**: `_epona_hook` guards against non-installing interpreter states and falls back safely to CPython; per-interpreter isolated state is not yet supported.
- **Alternative interpreters (PyPy, GraalPy)** and **CPython < 3.11**: Unsupported.
- **Note on CPython 3.11**: CPython 3.11 lacks `PyDict_Watch` (uses `ma_version_tag` dict-version guards), lacks `sys.monitoring` (uses `sys.settrace`), and predates PEP 709 inlined list comprehensions (`collection_fused_comp_int_50k` runs in CPython on 3.11; fused loops execute natively on 3.12–3.15).
- **Prepared set regions**: Automatic dispatch covers eligible two-argument functions on CPython 3.12–3.15 and uses precompiled kernels. On CPython 3.11 those set regions execute through the interpreter.

## Tier 1: Native Kernels & Compositions

| Operation / Kernel | Parity | Zero-Copy Buffer? | GIL-Released? | Notes |
| --- | :---: | :---: | :---: | --- |
| `try_unhex` / `try_hex_encode` | Bit-exact | Yes (`Py_buffer`) | No (single) | SIMD `@Vector(32, u8)` hex validation & decode |
| `try_parallel_unhex_batch` | Bit-exact | — | Yes (`std.Thread.Pool`) | 1.92× faster than C `binascii.unhexlify` loop |
| `try_is_ascii` / `try_count_byte` | Bit-exact | Yes | No | 32-byte SIMD scan |
| `try_xor_bytes` / `try_byte_freq` | Bit-exact | Yes | Yes (`>=16 KB`) | 32-byte SIMD repeating-key XOR |
| `try_sum_list` / `try_dot_list` | Bit-exact | — | No | `i128` overflow-checked `i64` / left-to-right IEEE-754 `f64` |
| `try_buffer_dot_f64` | Bit-exact | Yes (`array('d')`, `memoryview`, NumPy) | Yes (`>=4096`) | Zero-copy contiguous `f64` dot product |
| `try_fused_filter_affine_sum[_i64]` | Bit-exact | — | No | Single-pass filter + affine + sum |
| `validate_ascii_str` (`VerifiedStr`) | Exact | — | No | O(1) `Py_IS_TYPE` provenance bypass |
| `KernelRegistry` (version guards, `meta_path`, composition) | Exact | — | — | Guarded fallback via `GUARD_FALLBACK` |

## Tier 2: Runtime Schema & Binary Descriptors

| Schema Feature | `Schema` (`try_validate` / `try_check`) | `jsonschema` Hook | `BinaryLayout` / `LazyRecord` |
| --- | :---: | :---: | :---: |
| `int` (min/max bounds, strict bool rejection, bigint fallback) | Yes | Yes | `u8..u64`, `i8..i64` (BE/LE), `u256_be`, `varint_u64` |
| `float` (min/max, finite check, int coercion) | Yes | Yes | `f32`, `f64` (BE/LE) |
| `bool` | Yes | Yes | `bool` (`u8` in `{0, 1}`) |
| `str` (min/max length, ASCII, hex, `VerifiedStr`) | Yes | Yes | `len_u16_str` (UTF-8) |
| `bytes` (min/max length) | Yes | — | `fixed_bytes(N)`, `len_u16_bytes`, `len_u32_bytes` |
| `None` / `Optional[T]` / `Union[A, B]` | Yes | Yes (`type: [...]`) | — |
| `list[T]` (homogeneous/nested, min/max items) | Yes | Yes | Batch frames |
| `tuple[T1, T2, ...]` (heterogeneous) | Yes | — | `decode_tuple` |
| `dict[K, V]` | Yes | — | `decode_dict` |
| `TypedDict` / `@dataclass` / `pydantic.BaseModel` | Yes (with fingerprint guard) | — | — |
| Extra-field policies (`ignore`, `forbid`, `allow`) | Yes | Yes (`additionalProperties`) | `exact_len` guard |
| Fused zero-allocation aggregation | `CompiledSchema.filter_sum` | — | `BinaryLayout.batch_sum_field` |
| Deferred materialization | — | — | `LazyRecord` (`decode_lazy`) |

## Tier 3: Automatic Hot-Path Compilation Matrix

| Python Feature | Supported in Tier 3? | Semantic Guard / Fallback Behavior |
| --- | :---: | --- |
| `int` arithmetic (`+`, `-`, `*`, `//`, `%`, `**`, `&`, `|`, `^`, `<<`, `>>`, unary `-`, `~`) | **Yes** | Overflow-checked `i64` → clean deopt to Python bigint; div/mod-by-0 → `ZeroDivisionError`; floor-div/mod matches Python sign semantics |
| `float` arithmetic (`+`, `-`, `*`, `/`, `//`, `%`, `**`, unary `-`) | **Yes** | IEEE-754 left-to-right; div-by-0 / neg-pow-frac → clean deopt |
| `bool` logic & comparisons (`<`, `<=`, `==`, `!=`, `>`, `>=`, `not`, `and`, `or`) | **Yes** | Exact `PyBool_Type` vs `PyLong_Type` guards |
| Control flow (`if`/`elif`/`else`, `while`, `for`, `break`, `continue`, early `return`) | **Yes** | Labeled-switch CFG lowering; cold `raise` blocks deopt cleanly |
| Iterators (`range(1..3)`, `list`, `tuple`, `bytes`, `bytearray`, ASCII `str`, `zip(a,b)`, `enumerate`) | **Yes** | `range(..., 0)` deopts (`ValueError`); non-ASCII `str` deopts |
| Immediately consumed `sum` generators in verified mathematical regions | **Bounded** | CPython 3.12+ admission checks the complete caller and generator. Escaping generators and user callbacks stay in CPython. |
| PEP 709 inlined list comprehensions (`[f(x) for x in xs if p(x)]`, `sum([...])`) | **Yes** | Automatically fused into zero-allocation scalar loop when fed to `sum()` |
| Fresh local arrays (`[val] * n`, `[]`, `arr.append(v)`, `arr[i]`, `arr[i] = v`) | **Yes** | Local-only mutation (zero observable side effects on deopt); negative/OOB index → deopt (`IndexError`) |
| Static tuple unpacking & tuple returns (`a, b = b, a + b`, `return h, s, v`) | **Yes** | Unboxed registers; materialized as `PyTuple` only at `return` |
| `math.*` (`sqrt`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2`, `radians`, `degrees`, `exp`, `log`, `log2`, `log10`, `fabs`, `floor`, `ceil`, `hypot`, `pi`, `e`, `tau`) | **Yes** | Domain errors (`sqrt(-1)`, `log(0)`, `asin(2)`) → clean deopt (`ValueError`) |
| Builtins (`range`, `len`, `abs`, `min`, `max`, `sum`, `int`, `float`, `ord`, `zip`, `enumerate`) | **Yes** | Watched via `PyDict_Watch` on both module globals and `builtins` |
| Read-only closures (`LOAD_DEREF` scalars/math/builtins/self) | **Yes** | Guarded via `PyCell_GET` pointer checks on every call |
| Self-recursion (`fib`, `countdown`) | **Yes** | Guarded at depth 900 → deopt preserves `RecursionError` |
| External object mutation (`xs[i] = v` on parameter, `d[k] = v`), standalone generators, `async`, `*args`/`**kwargs`, arbitrary dynamic method dispatch, `try`/`except` bodies | **Rejected (stays in CPython)** | Cleanly blacklisted with diagnostic reason in `epona analyze` |
