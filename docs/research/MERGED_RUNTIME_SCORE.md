# Merged main runtime score

Tested [main at 288b7bc](https://github.com/mewmix/epona/commit/288b7bc475592c9ba796ca5e40484324abebba89). The source tree matches the final partial-execution research checkpoint. This experiment measures the compiler-free configuration with all three tiers enabled and optional partial execution off. No runtime behavior changed.

**Use stock CPython for the complete Ape workflows tested here.** Epona is useful for repeated encoding and decoding. PyPy leads the warm Python panel. For short processes the gap between Epona and PyPy is small relative to run variation.

| Score, higher is faster | CPython | Epona | CinderX | PyPy |
|---|---:|---:|---:|---:|
| Eight Python workers, first value | 100 | 120.5 | 28.3 | 163.2 |
| Same workers, sixth value | 100 | 119.2 | 104.6 | 469.3 |
| Same workers, complete processes | 100 | 108.0 | 47.7 | 109.1 |
| Two complete Ape workflows | 100 | 94.6 | 49.9 | unavailable |
| 15 Ethereum library batches | 100 | 274.0 | 48.9 | unavailable |

[Per-task times, full paired ranges, CPU, RSS and counters](../../benchmarks/competitive/results/merged-score/tables.md) · [Measurements, pilots and dependency logs](../../benchmarks/competitive/results/merged-score/)

## Interpretation

Each row stands alone. In each of five randomized blocks, divide stock wall time by runtime wall time for each task. Take the task's median ratio across blocks, then multiply the geometric mean across tasks by 100. There were 160 general workers, 45 Ape and Ethereum workers on 3.14 and ten supplementary 3.12 workers. Every worker had a fresh process and cache directory. The CPU times are for the Python process, excluding Anvil. Wall time includes child startup and shutdown. The host was shared, with affinity to CPU 1 and a two-CPU quota. Some unscored probes ran on another core. Full ranges retain scheduling and compilation outliers. Five blocks give directional evidence only.

CPython 3.14.10, Epona and CinderX 2026.11.23.0 auto share the interpreter and packages within each panel. PyPy 8.0.1 implements Python 3.11.17, so its comparison includes version differences. Activation checks verify the Epona hook, CinderX JIT and PyPy interpreter. Each pyperformance 1.14.0 worker runs task zero, one loop, five warmups and one measured value. The complete time includes all six observations and bootstrap. This selected panel includes two known Epona strengths. See the [broader historical comparison](CINDERX_COMPARISON.md) for a different workload mix and warmup schedule.

* Epona recorded 31,198 Tier 3 hits on spectral norm (3.06× warm) and 120,000 Tier 1 hits on Django templates (1.48×). All four engines produced identical spectral vector and rendered HTML digests in separate checks.
* Across the other six workers Epona recorded zero native hits and scored 98.3 warm and 95.5 whole-process. Nbody reached only 0.895× stock warm. Investigate screening overhead on numeric loops before expanding admission.
* PyPy achieved 22.64× on Richards and 19.34× on spectral norm warm. CinderX reached 2.34× on Richards and 1.87× on nbody. DeltaBlue was unstable across blocks. These short measurements cannot establish long-running JIT performance.

## Ape and Anvil

The same Solidity 0.8.28 portfolio ran through eth-ape 0.8.55 with the in-process tester and through Ape pytest with ape-foundry 0.8.14 and local Anvil 1.5.1. Each isolated copy used precompiled contracts. The test deploys four contracts, transfers an NFT, approves tokens, writes storage, funds a vault, verifies 48 ordered credits and the signed transaction hash, walks the trace and withdraws. All 30 runs matched on canonical calldata, receipt status, credits, logs and final state. Gas was 237,503 and signed length was consistent within each provider. Anvil returned 18,315 trace frames each time.

| Median wall seconds | CPython | Epona | CinderX |
|---|---:|---:|---:|
| Tester script | 2.848 | 3.127 | 6.503 |
| Ape pytest with Anvil | 5.253 | 5.520 | 8.909 |

The score uses paired ratios, so dividing these separate time medians can give different numbers. Epona lost every Anvil pair. Its median worker recorded 669 Tier 1 and four Tier 3 hits. CinderX compiled 500 functions in the median Anvil worker. The stock trace phase alone took 1.27 seconds versus 1.37 on Epona. Event decoding improved from 5.71 to 3.68 milliseconds. Profile trace conversion and plugin loading separately before spending more effort on small codecs.

The separate 128-round-trip Ape calldata batch reached **17.78×** stock with Epona, with 130 encode and 130 decode hits including setup and the first call. CinderX reached 0.24× during this early batch. Web3 codecs, flat ABI and RLP also gained, while nested ABI reached 0.917× stock and EVM transfers 0.960×. The batches share one process in fixed order and repeat fixed inputs. Each first and last digest matched across engines for every included case. The library score gives equal weight to each case, independent of application CPU share.

On 3.14 NumPy 1.26.4 built from source. Coincurve 21.0.0 lacked a compatible wheel and its source build failed looking for the CFFI license. All three engines used the Python eth-keys backend. The two Coincurve-dependent cases failed consistently and are excluded with errors retained. On the locked 3.12.14 stack all 17 batches passed with Coincurve and Epona scored 275.9 versus that interpreter's stock 100. PyPy's Ape installation failed building msgspec 0.23.0 against PyPy's C API. No performance score is assigned for missing runs.

**Public fork check.** A historical block request required archival access. Pinning the then-current block 26,624,168 through PublicNode worked. Stock, Epona and CinderX each read WETH decimals 18 and symbol WETH through Ape on the same loopback-only Anvil fork. No public transactions were sent. Fork network latency is excluded from every score. Replay may require a newer block or an archive provider.

## Where number-theoretic transforms fit

The [separate tester CPU profile](../../benchmarks/competitive/results/merged-score/profile.json.gz) covers the portfolio after provider setup. Its rows give file, line, function, calls, self CPU seconds and inclusive CPU seconds. Of 3.53 profiled seconds, eth_keys used 0.58 self seconds, eth 0.58, RLP 0.25 and trie 0.16. Jacobian doubling and addition alone took 0.43 seconds. Profiling adds overhead. No visible polynomial convolution or transform appeared. A 256-bit elliptic-curve operation, Keccak, ABI parsing and trie traversal offer no demonstrated NTT opportunity here.

1. **First candidate — exact dense integer convolution.** Look for SymPy-style polynomial products and all-coefficient reductions of the form `out[i+j] += a[i]*b[j]`. Recover the reduction through the existing frontend, require fresh private output, exact bounded integers, stable inputs and no externally visible intermediate stores. Benchmark against packed multiplication and direct vectorizable loops including conversion, plan setup and boxing.
2. **Second candidate — all-lag histograms.** For dense bounded counts per block, convolve one histogram with the reversed other to count event pairs at every lag. A pair-sum distribution uses ordinary convolution. Compare against direct sparse enumeration and a single-lag scan. The 48-event fixture is far too small. Keep the existing linear moment identities for squared differences.
3. **Conditional Ethereum candidate — blob or proof tooling.** Investigate repeated polynomial evaluation or interpolation over a roots-of-unity domain in a measured prover or blob builder. [EIP-4844](https://eips.ethereum.org/EIPS/eip-4844) uses 4,096 field elements per blob. That field and its representation differ from this control. Retain audited native KZG implementations. Blob commitments and proof verification need their own profiling.

[Exact convolution measurements](../../benchmarks/competitive/results/merged-score/ntt.md) compare benchmark-only C implementations via ctypes, including list conversion, allocation, roots and output boxing. Five seeded, shuffled inputs per length matched SymPy 1.14.0 integer convolution and, through 4,096, its modular NTT. The native NTT reached 0.63× direct at 2,048, 1.21× at 4,096, 2.16× at 8,192 and 6.51× at 32,768. Use 8,192 as a starting point for further experiments. This synthetic crossover supplies no production threshold or measured Ape gain.

The control zero-pads two length-n inputs to 2n and uses prime 998244353 with primitive root 3. For power-of-two n up to 32,768 and coefficients 0 through 127, 2n divides p−1 and each coefficient is at most n × 127² < p. Larger or signed coefficients need a proven bound and enough CRT primes for unique reconstruction, or fallback. Worst-case vectors passed ASan, UBSan and leak checks outside the ptrace sandbox. Rejected lengths and coefficient bounds were checked separately.

## Reproduction

From the repository root, the archived scores can be audited with standard Python alone.

```bash
export F=$PWD/benchmarks/competitive/frontier
export B=$PWD/benchmarks/competitive/results/merged-score
python "$F/score_report.py" | diff - "$B/tables.md"
gzip -dc "$B/ntt.jsonl.gz" | python "$F/ntt_table.py" | diff - "$B/ntt.md"
```

For new measurements, use a fresh W directory and follow [frontier setup](../../benchmarks/competitive/frontier/setup.sh) with these substitutions. Use the interpreter versions in host.txt, including PyPy 3.11.17. Use the archived c14.txt and pp.txt freezes for those environments. Use the frontier c12 and ape locks for the 3.12 manifest and supplemental Ethereum workers. Build the precompiled core with Zig 0.14.1 and hooks with GCC 14 at -O3. Prepare the project once with benchmarks/competitive/ethereum/prepare.sh. The additional 3.14 Ape environment requires a source build of NumPy. The driver expects the W, F, PATH and HOME exports from setup and uses CPU 1 unless CPU is set.

```bash
uv venv --python "$W/c14/bin/python" "$W/ape-c14"
CC=gcc CXX=g++ uv pip sync --python "$W/ape-c14/bin/python" "$B/ape-c14.txt"
ln -s "$W/c14-src" "$W/ape-c14-src"
for group in general ape crypto12; do
    python "$F/merged_score.py" "$group" >"$W/$group.jsonl"
done
for mode in stock pre pypy cinder; do
    name=c14
    if [ "$mode" = pypy ]; then name=pp; fi
    PYTHONPATH="$W/c14-src" "$W/$name/bin/python" "$F/score_check.py" "$mode"
done >"$W/checks.jsonl"
cp -r "$W/compiled" "$W/profile"
(cd "$W/profile" && PYTHONPATH="$PWD" FRONTIER_RESULT="$PWD/state.json" \
    "$W/ape-c14/bin/python" "$F/apescenario_profile.py")
bash "$F/ape_fork.sh" 26624168
gcc -std=c11 -O3 -shared -fPIC "$F/ntt_control.c" -o "$W/control.so"
"$W/c12/bin/python" "$F/ntt_control.py" "$W/control.so" >"$W/ntt.jsonl"
gcc -O1 -no-pie -fsanitize=address,undefined -fno-sanitize-recover=all \
    "$F/ntt_sanitize.c" -o "$W/san"
"$W/san"
```

The archive retains initial dependency failures, the first Anvil timeout under sandbox networking, the archive RPC denial and unscored pilots. The final local Anvil jobs had loopback access. The fork script needs public RPC and can select the current block if the argument is omitted.
