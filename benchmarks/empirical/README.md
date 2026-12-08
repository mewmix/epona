Measured on af8556a4685c7d6cf82c27324b66147be4f671cc, CPython 3.12.16,
Linux x86_64 6.18.64, AMD EPYC 9V74 (affinity 0–8). Zig 0.14.1
ReleaseFast -fPIC, GCC 14.2 -O3 -fPIC for the C extensions.
The interpreter's configured clang linker was unavailable. The baseline used
sysconfig.get_config_vars()['LDSHARED'] = 'gcc -shared' before running native/build_native.py.

Run python benchmarks/run_benchmarks.py for the legacy suite and
python benchmarks/startup.py for randomized fresh processes (nine per tier configuration).
The JSON files retain the original measurements. The legacy suite's Pydantic fused row
uses inequivalent validation workloads. Its allocation counts are positive snapshot
differences and exclude native allocations. Its coverage counter measures calls.
The 28 baseline tests passed. In a separate instrumented run of the differential
tests, per-code hook counters at uninstall reported 80 arithmetic, 243 poly_loop
and 274 int_pipeline native hits. The binascii differential test calls stock binascii.

pyperformance 1.14.0 could not bootstrap its isolated worker from pypi.org
(DNS failure while installing setuptools and wheel). Hardware perf counters and
dedicated multicore hardware were unavailable.
