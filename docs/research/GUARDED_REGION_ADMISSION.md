# Guarded region admission

This checkpoint starts from `main` at `e80997b`, which includes optimization precedence and adaptive prepared set algebra. The Windows random-library, abstract-real and diverse workload files were unavailable for this checkpoint. The supplied Windows dev24 result is historical evidence. The four pinned local cases below are independent diagnostics and preserve their library implementations.

`epona.install(admission_diagnostics=True)` records native screening and admission stages, including untouched code, module exclusions, structural failures, the compiler-free policy, call shape, argument types, hotness, compile triggers and dependency failures. `runtime.tier3.admission(fn.__code__)` joins those marks to the runtime's lift, lowering and profitability decisions and shows native hits and guard failures. Binding failures are distinguished from unsupported operations, opcodes and local or operand types. Query it while the runtime is active. The native audit stores marks in separate code extras only when enabled. Existing counters supply the hit counts. The Python audit associates decisions with code identity. It holds weak references to audited code objects.

For CPU attribution, the runner profiles the stock operation and then invokes the identical operation without a profiler under admission diagnostics. Diagnostic CPU shares come from the stock profiler. They do not measure clean accelerated timings. Output digests agree in both runs. The Pygments source is frozen at the main revision, and Packaging uses the checked-in Ethereum requirements lock from that revision. Babel's UTC instants and locales and OpenPyXL's sheet cells are deterministic. The capture records package versions and input digests. [Raw admission census](../../benchmarks/competitive/results/guarded-region-admission.json.gz)

| Local case | Highest admission blockers by exclusive CPU share | Compile attempts | Native hits |
| --- | --- | ---: | ---: |
| Pygments | Structural 48.0%, C or builtin 50.8% | 0 | 0 |
| Packaging | Argument types 38.4%, structural 23.2%, call shape 10.8% | 1 | 0 |
| Babel | Argument types 47.9%, call shape 19.4%, structural 5.3% | 3 | 0 |
| OpenPyXL | Argument types 42.9%, structural 25.4%, call shape 17.8% | 5 | 0 |

`RegexLexer.get_tokens_unprocessed` and `HtmlFormatter._format_lines` stop at generator admission. `Tokenizer.check` and `Tokenizer.expect` are excluded by signature and the parser's `Tokenizer` receiver fails argument observation. Babel's locale dictionary and datetime-format receivers are outside the typed input domain. OpenPyXL's worksheet and cell receivers fail the same gate, with additional generator and keyword/default call boundaries. None of these local profiles supports lowering hotness thresholds.

## Reproduce

Use CPython 3.12, a native build, Pygments 2.21.0, Packaging 26.4, Babel 2.18.0, OpenPyXL 3.1.5 and et-xmlfile 2.0.0.

```sh
PYTHONPATH=src python benchmarks/competitive/admission_census.py --output admission.json
```
