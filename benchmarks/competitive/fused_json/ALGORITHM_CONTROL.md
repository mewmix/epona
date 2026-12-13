# Independent algorithm control

Base: a309ff5. This separate container experiment isolates the algorithmic contribution using the same 4096-record, 128-query fixture as the fused JSON campaign. The two functions accept the parser as an argument; the original campaign uses a module binding. Both controls materialize all records. The manually rewritten control computes integer first and second moments in one pass, then evaluates the quadratic for each query. It is not transparent acceleration.

Linux x86-64, Intel Xeon Platinum 8573C, CPython 3.13.5, orjson 3.11.9. Seven randomized paired blocks, 28 fresh processes, one CPU affinity, one initial and four timed calls per worker. All 28 digests matched. The enclosing container command reached its timeout after writing the complete results and printing the summary; no missing benchmark rows. Process times include container subprocess launch and are unusually high and noisy. Retain the outliers.

| Mode | Warm median (ms) | Paired warm speedup | Paired process speedup |
| --- | ---: | ---: | ---: |
| stdlib + original | 36.314 | 1.00 | 1.00 |
| orjson + original | 35.363 | 1.04 | 1.00 |
| stdlib + manual moments | 2.506 | 14.64 | 1.19 |
| orjson + manual moments | 1.621 | 22.21 | 1.18 |

Faster parsing alone does little for this diagnostic. Algebraic factorization is the dominant improvement in the materialized control. Do not divide these measurements by the earlier branch's fused timings: the machines, interpreter and harness differ. Run all controls alongside the fused candidate on the same machine before claiming a speedup against manually optimized Python.

Reproduction:

    python benchmarks/competitive/fused_json/algorithm_control.py --output /tmp/algorithm-control.json

The harness additionally accepts stock, fast, orjson, cinder-stock, cinder-fast and cinder-orjson via --engines (include stock for paired baseline). On a compatible CinderX installation run:

    python benchmarks/competitive/fused_json/algorithm_control.py --engines stock fast cinder-stock cinder-fast --output /tmp/cinder-control.json

The CinderX options are untested in this container and record whether the function actually compiled; do not label a noncompiled function as JIT acceleration. Running the script under PyPy with a compatible parser is another pending control. CinderX, PyPy and fastsimdjson were unavailable here; network access to GitHub was unavailable, and the fused research wheel was not built or tested. No runtime changes, portability claims or production qualification.

Raw paired samples: ../results/fused-json/algorithm-control.json.
