# EIP-712 Safe transaction qualification

On this host, Epona dev32 did not produce a meaningful application-level gain: the median for 5,000 transactions was 1.135 s stock and 1.144 s with Epona (0.992× stock/Epona). All 5,000 ordered hashes matched in every one of the ten fresh processes, and all hashes were distinct. The test suite passed 427 tests in each mode. This is one workload on a shared Linux host, not a general performance claim.

## Method and results

`bench.py` uses upstream `create_safe_tx_def(version="1.3.0", ..., chain_id=1)` once per process and `hash_message()` on 5,000 newly constructed SafeTx objects. Nonce, value and four-byte data vary deterministically; other fields use defaults. Timed wall time includes constructing and hashing each message and collecting hashes, but excludes imports, installation, definition creation, serialization of results and process startup. No separate warmup is performed, so the timed work includes any specialization caused by that work. Five blocks use fresh subprocesses with randomized mode order (seed 712), `PYTHONHASHSEED=0`, no CPU pinning, and disk cache disabled. Exact ordered hashes are compared in the parent outside the timer; the JSON includes a SHA-256 digest of their concatenation as an audit fingerprint. Results are not independent confidence intervals and this short run cannot establish small differences.

| Block | Stock (s) | Epona (s) | Stock/Epona |
|---|---:|---:|---:|
| 0 | 1.162 | 1.200 | 0.968 |
| 1 | 1.149 | 1.143 | 1.005 |
| 2 | 1.122 | 1.144 | 0.981 |
| 3 | 1.135 | 1.182 | 0.960 |
| 4 | 1.114 | 1.118 | 0.997 |

The full precision samples and snapshots before and after each timed run are in `results.json`. In all five Epona processes, the runtime reported zero native hits, zero counted fallbacks and zero guard failures, compile triggers, VM compilations or compilation milliseconds. The counter named fallback counts explicit runtime fallback events, not every frame executed by CPython; zero therefore does **not** mean the workload ran natively. The reported compile time is zero, not a direct measurement of all admission overhead. Installation took 9.4–17.0 ms and definition setup 1.0–1.2 ms with Epona; these are outside the main timer. Stock setup and installation samples are also in the JSON.

Host: Linux x86-64, Intel Xeon Platinum 8573C, CPython 3.12.14; Epona official dev32 manylinux wheel SHA-256 `bca0c27ebcaaa0d2d46ab57f1869d6cb4e4728af8628117726ab6f2b12f15992`. Upstream EIP-712 commit `6d3dd88618bca734cb494361e47e5ce054932dab` (0.3.4). Epona source checkpoint `e1fde7770d2dcd3826591fc5a9f456ad2c23869b`. Exact dependency versions are in `requirements.txt`.

## Profile and opportunities

`profile.txt` is a separate stock cProfile run of the same workload; instrumentation changes timings, and cumulative entries overlap. It shows 5,000 calls to `hash_message`, 10,000 `encode_data`/ABI encode calls, 30,000 Keccak calls, and repeated domain and type construction. Three promising hypotheses to qualify, without assuming they are safe or currently supported:

1. Reuse guarded immutable domain separators and type hashes/metadata for a stable SafeTx schema and domain. The profile shows 5,000 domain hashes and 10,000 type hashes. Invalidation must account for mutable domain and model state.
2. Specialize the repeated fixed-schema ABI encoding path, including address normalization and field validation, while retaining exact type checks, errors and fallback. ABI `encode` accounts for 1.940 s cumulative under profiling; this overlaps other entries.
3. Reduce repeated Keccak setup and Python/native crossings or batch the fixed-layout hashing pipeline. There are 30,000 Keccak calls; profile time includes both Python wrappers and native work. Measure cryptographic and marshaling costs independently before choosing an approach.

These are candidates for research, not implemented changes or measured speedups. Type/domain reuse and batching must preserve upstream behavior for mutable inputs and error ordering.

## Reproduce

Use a fresh Python 3.12 virtual environment on compatible Linux x86-64. The following installs the official release wheel and the pinned upstream checkout; substitute the appropriate official dev32 wheel on other platforms. Run from this repository root:

```sh
python3.12 -m venv /tmp/eip712-env
. /tmp/eip712-env/bin/activate
git clone https://github.com/ApeWorX/eip712.git /tmp/eip712-upstream
git -C /tmp/eip712-upstream checkout 6d3dd88618bca734cb494361e47e5ce054932dab
pip install -r benchmarks/competitive/eip712/requirements.txt
pip install --no-deps -e /tmp/eip712-upstream
pip install 'https://github.com/mewmix/epona/releases/download/v0.1.0.dev32/epona-0.1.0.dev32-cp312-cp312-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl'
python benchmarks/competitive/eip712/bench.py --output /tmp/eip712-results.json
(cd /tmp/eip712-upstream && python -m pytest -o addopts='')
(cd /tmp/eip712-upstream && python -c 'import epona,pytest; r=epona.install(enable_zig_jit=False, enable_disk_cache=False); raise SystemExit(pytest.main(["-o", "addopts="]))')
python benchmarks/competitive/eip712/bench.py --worker stock --profile > /tmp/eip712-hashes.json
python -c 'import pstats; pstats.Stats("profile.pstats").strip_dirs().sort_stats("cumulative").print_stats(35)'
```

The profile command writes `profile.pstats` in the current directory. The upstream test logs are saved alongside the results. Tests were run without upstream's default coverage instrumentation to avoid adding unrelated overhead; no upstream source was edited.
