# Single-pass escaping of short strings

The committed application census identified HTML escaping and safe-string construction as material costs in Jinja2 and Django. Their existing Epona hooks both call the same native UTF-8 escaper. It measures the escaped length before writing a string with special characters. The bounded experiment used the existing writer once for inputs of at most 64 UTF-8 bytes. The largest expansion is six bytes per input byte, so the existing 2,048-byte stack buffer is sufficient. Every replacement increases the output length. Equal input and output lengths therefore preserve the existing path that reuses the input string. Long strings still use sizing and allocate only when the measured output exceeds the stack buffer. [Application census](../../benchmarks/competitive/COMPETITIVE_LEDGER.md#9-p02--time-weighted-application-census-22-real-apps-and-pyperformance-workloads) · [Candidate patch](../../benchmarks/competitive/results/short-escape-probe.patch.gz)

## Qualification

Nine fresh interleaved blocks ran the unchanged application functions with the existing benchmark runner. CPython 3.12.14, Jinja2 3.1.6, MarkupSafe 3.0.3 and Django 6.1.4 were installed on Linux x86-64. All 81 workers produced matching digests. Current Epona and the candidate recorded 76,806 Tier 1 hits per Jinja2 worker and 102,400 per Django worker, with zero fallback calls. The existing JSON workload exercised the unsupported control and recorded zero Tier 1 hits. CPU time, first calls, process wall time and RSS are retained in the samples. The focused application suite passed with the candidate. [Paired samples](../../benchmarks/competitive/results/short-escape-apps.json.gz)

| Workload | Warm vs current Epona | Paired 95% bootstrap interval | Complete process vs current Epona |
| --- | ---: | ---: | ---: |
| Jinja2 template rendering | 1.06× | 0.97–1.17× | 0.99× |
| Django template rendering | 1.01× | 0.97–1.08× | 1.00× |
| Stdlib JSON decoding | 1.04× | 0.96–1.10× | 1.07× |

**Defer adoption.** The shorter path gave no decisive incremental speedup in either application. The Django fixture uses escape-free short inputs, where the original measurement step already returns without writing. The Jinja2 fixture uses short inputs with replacements, where the candidate removes a traversal. The results bound the impact of saving that traversal in these workloads.

The same review found a pre-existing exception mismatch for strings with lone surrogates. CPython strings can contain these code points, and the original Django and MarkupSafe callables escape the surrounding HTML characters while retaining them. Epona now declines the UTF-8 kernel on `UnicodeEncodeError`, allowing the existing call path to produce the expected string and type. Other conversion errors propagate. Differential tests cover public callables, compiled templates and the native capsule's replay path.

## Reproduction

Apply the compressed patch to a research checkout of `3b3dcbf` and build its native extension. Build a separate unmodified package from the same revision. Supply both package roots to the existing runner.

```sh
python benchmarks/competitive/dataflow.py \
  --engine "stock=$PYTHON" --engine "current=$PYTHON,$CONTROL/src" \
  --engine "candidate=$PYTHON,$CANDIDATE/src" --samples 9 --calls 60 \
  --case jinja2_render:1:existing --case django_template:1:existing \
  --case json_decode:1:existing --output "$WORK/short-escape-apps.json"
```
