# Exact numeric conversion probes

This checkpoint follows `a6dd113`. It adds independently switchable numeric kernels to the pinned CPython 3.12.14 JSON research extension. The source checksum, existing structural decoder, application fixtures and original encoder remain the controls. The C++ kernels are build-time research dependencies. The packaged runtime does not import them.

## Conversion contracts

- **Eisel–Lemire.** The scanner retains CPython's grammar and passes the exact token range to pinned fast_float when the default float converter is active. The candidate uses the 64-character bound and round-to-nearest guard. It directly boxes a finite result from full-range consumption. An ambiguous wider token, range error, rejected lexical form, non-default rounding mode, or callback uses the original scanner conversion. The direct string workload uses CPython for Unicode decimal digits, whitespace and underscores when the bounded path declines. [fast_float](https://github.com/fastfloat/fast_float/tree/88b1e5321c6918cbe091afd76728296290668403)
- **Dragonbox.** Pinned Dragonbox supplies nearest-even shortest decimal digits for finite binary64. The shim renders fixed notation at decimal exponents −4 through 15, emits a signed and at-least-two-digit scientific exponent otherwise, and preserves the fixed-form `.0` and the sign of zero. CPython retains nonfinite and subclass handling. [Dragonbox](https://github.com/jk-jeon/dragonbox/tree/beeeef91cf6fef89a4d4ba5e95d47ca64ccb3a44)
- **Scalar reciprocal.** Unsigned nine-digit chunks use `(n*3435973837)>>35` for exact division by ten, then subtract the exact quotient product for the digit. Wider exact Python ints and subclasses use the original integer representation. The accepted signed-64-bit domain stays below CPython's minimum configurable decimal digit limit. [Committed reciprocal proof](../../benchmarks/competitive/results/shape-decimal-proof.json)
- **Champagne Gareau–Lemire.** The independent implementation of the paper's eight-digit IFMA method splits integers into base-10⁸ chunks. Each lane uses `c=floor(2**52/10**k)`, takes the low 52 bits of `c*(n+1)`, then multiplies that fraction by ten and extracts the high bits. For each divisor `d`, the offline check establishes `0 < (2**52 mod d)*10**8 < 2**52`. Consequently the scaled error lies strictly between zero and one residue step, yielding the correct digit at all positions including exact boundaries. CPU dispatch selects the scalar path without AVX-512IFMA. [Algorithm](https://arxiv.org/abs/2604.26019)

The differential runner checked 82,634 exact strings and 46,528 bitwise float parse outcomes per build, with AVX-512IFMA available. It also checked signed zero, overflow, underflow, NaN payload spellings, 19-digit integer boundaries, arbitrary-precision integers and the active integer digit limit, custom hooks, and the existing JSON contracts. The same probes passed with ASan and UBSan.

## Paired timing

Five randomized fresh-process blocks used the existing JSON runner. Times below are paired warm speedups against the identical-source numeric control, using the same Python and native compilation settings. JSON calls the standard-library entry points. CSV, string and logging cases explicitly route conversion through an injectable function and preserve output, so they measure feasibility of an adapter rather than transparent application coverage. [Read samples](../../benchmarks/competitive/results/numeric-conversion-read.json.gz) · [Write samples](../../benchmarks/competitive/results/numeric-conversion-write.json.gz)

| Workload | Eisel–Lemire | Dragonbox | Scalar integer | IFMA integer | Combined |
| --- | ---: | ---: | ---: | ---: | ---: |
| Canada JSON decode | 2.57× | | | | 2.58× with shape |
| Repeated numeric-record JSON decode | 1.71× | | | | 2.53× with shape |
| Numeric string-to-float | 4.61× | | | | |
| Numeric JSON encode | | 2.48× | 1.01× | 1.05× | 2.58× |
| CSV write | | 1.62× | 1.00× | 1.04× | 1.70× |
| Logging format and write | | 1.53× | 1.01× | 1.01× | 1.79× |
| Float-to-string | | 5.74× | | | |
| Integer-to-string | | | 1.02× | 1.10× | |

The repeated-record shape-only control was 1.22× and the numeric-only control was 1.71×. The combined candidate improved on each, with 1.37× complete-process speedup against the plain control. Canada was close to parity with shape alone, so there was little independent structural upside. Complete-process Canada speedup was 1.78× with Eisel–Lemire alone. CSV and logging combined process gains were 1.29× and 1.36×. The raw results include startup, wall/CPU time, RSS and exact output digests.

**Keep the float kernels and composition as research candidates.** Their measured feasibility warrants application exposure work before adoption. The integer kernels passed parity. Their incremental results were small outside direct integer conversion, so the evidence does not support a production default change.

## Reproduction

Check out the revisions in `benchmarks/competitive/json_feasibility/numeric_inputs.json` under the dependency directory as `fast_float` and `dragonbox`. Build with `build_probe.py CPYTHON_JSON_C LAB --numeric-deps DEPS`. Set `PYTHONPATH=LAB` for `numeric_contracts.py`. The existing `bench.py` accepts the `numeric_*` engines and `numeric-*` cases. `numeric_shape_control` enables the existing mixed-layout scanner alone, and `numeric_shape` combines it with the float and SIMD integer kernels. ASan/UBSan use `--sanitize` and the existing preloaded sanitizer setup.
