# Automatic indexed aggregation

## What runs

Tier 3 recognizes a complete two-argument function. The two inputs may appear in either order. The result is an ordered list, including repeated queries and zero for each empty selection. A fresh local list and append loop can express the same computation as the following inlined comprehensions on CPython 3.12+.

```python
def frequencies(symbols, names):
    return [sum([1 for symbol in symbols if symbol == name]) for name in names]


def volume(observations, windows):
    return [sum([value for day, value in observations if lo <= day < hi])
            for lo, hi in windows]


def projections(volumes, prices):
    return [sum([shares * price for shares in volumes]) for price in prices]
```

The explicit loop starts a local total at integer zero for each query, uses `+=` and appends the total once. For unfiltered addition and multiplication a single zero-initialized total across both loops may also return a scalar. The [workloads](../../benchmarks/competitive/indexed_aggregation.py) and [tests](../../tests/test_aggregation.py) give executable examples.

| Selection and term | Plan and cost for n rows and m queries |
| --- | --- |
| `key == query` | Assign compact IDs with the prepared set key table and accumulate by ID. Expected O(n + m). |
| `key < query`, `<=`, `>`, `>=`, or `lo <= key < hi` | Sort once and accumulate inclusive prefixes. Binary searches select the correct duplicate boundaries. Empty and reversed windows yield zero. O(n log n + m log n). |
| Unfiltered `query * value` or `query + value`, either operand order | Reuse the widened SIMD sum S of the inner domain. Emit `query * S` or `n * query + S`. For scalar totals also reduce the outer domain once. O(n + m). |

Filtered reductions add an integer value or literal one. A scalar row is its own key and value. An unpacked row holds a key and integer value. Exact lists and tuples are accepted for both domains, pairs and bounds. Equality keys must form one family of exact strings, bytes or signed 64-bit integers. All arithmetic operands and range keys are exact signed 64-bit integers. Inputs with booleans, floats, subclasses or larger integers fall back. The equality cost assumes bounded key hashing and comparison. Probing is capped at 64 attempts.

## Admission and safety

The [immediate specialization follow-up](IMMEDIATE_MATH.md) normalizes equivalent reductions before verifying the entire bytecode, exception table, names, constants, local count and stack size. On CPython 3.12+ builtin `sum` may immediately consume a verified generator instead of an inlined list. External closure values, arbitrary calls and observable writes remain unsupported. The two-iterator forms cannot match the complete mathematical range or recurrence kernels. The normal Tier 3 hook guards tracing and monitors, and watches the original `sum` binding for comprehensions. A collection callback or a near generation-zero threshold declines native execution.

The plan records the inner argument, predicate or separable operator, pair projection, count versus value and scalar versus ordered output. The cost model in `native/aggregate_snapshot.h` compares conversion, strategy work, dispatch and boxing with a repeated scan. Preparation must cost less than 65% of estimated stock time. This is a heuristic. The analysis report predicts the strategy by shape and size. Every call still checks actual rows and queries under the GIL. Empty domains, more than 262,144 combined entries, allocation failure and unsupported shapes decline indexing. A late miss discards private storage and executes the original Python frame. No index or borrowed key survives a call.

A prefix or group has magnitude at most 2^81. Even summing every signed 64-bit product across the two domains gives magnitude at most 2^162. Zig uses signed 128-bit prefixes and sums, 256-bit factored products and the existing wide Python integer boxer. There is no floating-point reassociation. Peak auxiliary space is O(n + m).

## Original qualification before first-call admission

Measured on Linux x86-64, AMD EPYC 9V74, CPU 0, GIL-enabled CPython 3.12.14, Zig 0.14.1 ReleaseFast baseline and GCC 14.2. Both builds used the same compiler settings. Five randomized blocks ran stock CPython, main `595ff96` and candidate `8c67c15` in fresh workers with identical JSON inputs. Both Epona modes disabled Zig JIT and disk caching. Each function ran unchanged in all three modes. The runner checked identical result digests, first and last outputs, per-code hits and the candidate's compilation records.

The symbol corpus reuses the prepared-set benchmark's 128 standard-library files, with one record per distinct name per file. The historical series uses Matplotlib 3.10.8's 1,047 GOOG daily observations. Windows include the preceding 29 calendar days and the current day. The projections apply each observed closing price in integer cents to all share volumes. The package case totals UTF-8 bytes of Requires-Dist strings by normalized dependency name, including optional requirements, from 130 installed distributions. Corpus extraction, conversion to Python inputs and query selection happen outside call timings. No index is supplied. Each timed call includes dispatch, validation, snapshot, index or factorization, output materialization and teardown.

### Whole workload

Median fresh worker time for all four workloads at all sizes was **174.46 ms** versus **2,360.82 ms stock (13.53×)** and **1,818.58 ms main (10.42×)**. This includes interpreter startup, input decoding, import, installation, cold calls, attachment, timed batches, small controls, checks and shutdown. It excludes the parent process that extracts the corpora. A preliminary single block with ten calls per non-tiny case took 171 ms versus 1,219 ms stock and 1,073 ms main. Startup and first scans weigh more heavily in short runs.

The following medians cover the first 20 full-size calls per function, including the first interpreted scan and second-call attachment. Each worker installs once before the four functions.

| Workload | Stock ms | Main ms | Candidate ms | Candidate first / second ms |
| --- | ---: | ---: | ---: | ---: |
| Symbol frequency | 498.53 | 492.43 | 30.01 | 24.75 / 3.97 |
| Trailing volume | 487.64 | 480.78 | 26.26 | 24.18 / 0.46 |
| Dependency bytes | 124.64 | 122.79 | 7.51 | 6.09 / 0.93 |
| Notional cents | 651.83 | 218.57 | 32.55 | 31.35 / 0.54 |

### Warm complete calls and scaling

Median time per call over the following 18 calls in each 20-call batch, in microseconds. Main already fuses the notional comprehension through the VM. It recorded 270 warm hits there and zero on the other three. The candidate recorded all 1,080 eligible hits with zero guard misses.

| Workload | n × m | Stock µs | Main µs | Candidate µs | vs stock | vs main |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Symbol frequency | 1,024 × 128 | 1,519 | 1,536 | 12.45 | 122× | 123× |
| | 2,048 × 256 | 6,142 | 6,166 | 26.16 | 235× | 236× |
| | 4,096 × 512 | 24,951 | 24,655 | 67.31 | 371× | 366× |
| Trailing volume | 261 × 261 | 1,638 | 1,583 | 16.83 | 97× | 94× |
| | 523 × 523 | 6,095 | 6,078 | 32.67 | 187× | 186× |
| | 1,047 × 1,047 | 24,410 | 24,060 | 81.16 | 301× | 296× |
| Dependency bytes | 244 × 97 | 376 | 384 | 6.50 | 58× | 59× |
| | 488 × 195 | 1,545 | 1,549 | 13.31 | 116× | 116× |
| | 977 × 391 | 6,237 | 6,142 | 30.54 | 204× | 201× |
| Notional cents | 261 × 261 | 2,000 | 614 | 8.11 | 247× | 76× |
| | 523 × 523 | 8,134 | 2,412 | 16.26 | 500× | 148× |
| | 1,047 × 1,047 | 32,741 | 9,545 | 37.94 | 863× | 252× |

With roughly four times as many rows and queries, stock time grew 14.9–16.6× and candidate time grew 4.7–5.4×. On 4 × 3 controls the candidate recorded zero hits in 20,000 timed calls. Stock was preferable. Median stock/main/candidate times in nanoseconds were 427/444/834 for symbols, 636/601/971 for windows, 338/368/717 for dependencies and 660/378/1,085 for projections. Declining preparation still costs hook and guard time.

### Reproduction

Use the same interpreter for both built trees. The fixture reader needs NumPy, Matplotlib and packaging in the benchmark environment only. Installed metadata and standard-library files vary by environment. The report includes the input digest and exact revisions.

```sh
python benchmarks/competitive/indexed_aggregation.py --baseline-src ../epona-main/src --blocks 5 --output samples.json
python benchmarks/competitive/bitset_controls.py --baseline-src ../epona-main/src --repeats 5 --output controls.json
```

[Raw samples](../../benchmarks/competitive/results/indexed-aggregation.json.gz) · [Initial ten-call pilot](../../benchmarks/competitive/results/indexed-aggregation-pilot.json.gz) · [Startup, unsupported frames and lifecycle controls](../../benchmarks/competitive/results/indexed-aggregation-controls.json.gz)
