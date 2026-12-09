# Transparent JSON acceleration feasibility

The experiment starts at the validated `perf/mathematical-frontier` commit `e533920`. The rejected dataflow experiment is preserved on its own branch. The JSON comparison pins unmodified pyperformance workloads, public corpora and reference source revisions. [Input manifest](../../benchmarks/competitive/json_feasibility/inputs.json)

The transparent comparison uses the standard-library entry points and existing applications with unchanged sources. The alternative API comparison requires fully materialized Python results and includes any input or output conversion. Encoding reports exact text equality separately from round-trip value, type and order equality. Parser-only measurements have a separate denominator. Nonfinite values, arbitrary integers, Unicode, duplicate keys, user hooks and errors are contract probes even when an alternative API and CPython agree on the common corpus.

The minimum recoverable share for 1.5× throughput is one third of total time, even if that work becomes free. Native attribution and corpus variation guide the selection of a single prototype. Qualification requires error and fallback parity, representative transparent throughput, and gains in two unchanged applications.
