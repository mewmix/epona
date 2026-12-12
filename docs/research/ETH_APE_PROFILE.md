# Ape application profile

**Decision** — Keep stock for the tested CLI and local project. Precompiled Epona is a candidate for services dominated by repeated simple Ethereum codecs. The application data do not establish a complete Ape speedup.

## Complete processes

CPython 3.12.14, eth-ape 0.8.55, ape-solidity 0.8.7, solc 0.8.28, ape-foundry 0.8.14 and Anvil 1.5.1. Times in ms are marginal medians. Ratios are medians of paired stock/engine times with 95% bootstrap intervals. Seven blocks per command, with eight extra blocks for eth-tester tests. The additional blocks used CPU 2 instead of CPU 0. Keep the 5.74 s Zig observation in the sample.

| Command | Stock | Pre | Zig | Pre ratio | Zig ratio | Pre hits T1 / T3 | Zig compile ms |
|---|---:|---:|---:|---|---|---:|---:|
| ape --help | 988 | 1081 | 1032 | 0.950 [0.864,0.966] | 0.993 [0.911,1.013] | 0 / 0 | 0 |
| ape compile, empty build | 1325 | 1265 | 1357 | 1.051 [0.856,1.064] | 1.024 [0.937,1.097] | 170 / 0 | 0 |
| ape compile, cached | 966 | 945 | 971 | 1.022 [0.906,1.116] | 0.994 [0.879,1.005] | 0 / 0 | 0 |
| ape test --collect-only | 2280 | 2471 | 2481 | 0.920 [0.855,1.003] | 0.919 [0.910,0.985] | 2 / 4 | 123 |
| ape test | 3267 | 3223 | 3526 | 0.986 [0.938,1.036] | 0.932 [0.886,1.012] | 2976 / 4 | 197 |
| ape test --network ethereum:local:foundry | 5323 | 5144 | 5448 | 1.013 [0.943,1.094] | 0.914 [0.897,1.003] | 669 / 4 | 129 |
| Standalone eth-tester script | 2322 | 2428 | 2546 | 0.956 [0.842,1.067] | 0.941 [0.858,0.970] | 2965 / 4 | 172 |

The launcher resolves the installed console entry via distribution metadata after activation. Direct stock help took 996 ms versus 988 ms through the launcher. The small reversal is within run variation. Metadata lookup alone took 16.8 ms on the stock test path. Median engine startup across Ape commands was 3.16 ms precompiled and 3.27 ms Zig. Later lazy work and compilation are charged to the command.

## What ran

One checked-in Solidity project combines a scalar store, OpenZeppelin 5.2.0 ERC-20 and ERC-721 contracts and a test-only 1:1 vault with allowance, deposits, withdrawals and batched nested lots. This small DeFi-style custody example exercises a single integration test. The public provider test accounts deploy four contracts, transfer an NFT, approve funds, update storage eight times, deposit 12 lots with four amounts each and withdraw. The same scenario runs in pytest and via a Python script. No external RPC, funds, fork or credentials.

All 178 launcher processes exited successfully. The 42 compiler manifests agreed on contract types. All 87 scenarios agreed on final balances, allowance, ownership, storage, deposit calldata, value, success, receipt log count and all 48 indexed credits in order. The test hashes each serialized signed transaction against its receipt. Compare gas, trace kind and signed length within each provider. Provider block timestamps and transaction identifiers are not fixed across fresh chains. Only the mock provider returns a fixed wire-level result.

## Time distribution and limits

Stock standalone medians include lazy plugin discovery and registration 267 ms, project discovery and configuration 264 ms, compiler discovery 131 ms, artifact access 2.8 ms, provider setup 512 ms, and scenario plus disconnect 680 ms. The initial 0.1 ms import loads a lazy module. Within the scenario, accounts took 22 ms, deployment 53 ms, transfers and writes 487 ms, deposit 59 ms, event decoding and filtering 5.5 ms and transaction serialization and hashing 0.8 ms. Nested medians need not sum.

Anvil's 18,315 frame trace took 1.71 s including RPC and iteration. The bundled provider supplies a receipt-based trace object without tracing RPC. Their test times cannot isolate relative EVM speed. Stock child CPU medians were 320 ms for fresh compilation, zero for cached compilation and 200 ms for the Anvil command. The mocked Web3 provider includes middleware, contract transaction construction, call decoding and balance lookup without transport or EVM execution. It measured 1.127× [1.099,1.208] precompiled. Separate eth-tester snapshot, transfer and revert measured 1.049× [0.965,1.153].

A separate precompiled script diagnostic wrapped Epona's native try functions. Inclusive time there was 0.11% of script wall, including declines and timer overhead. This measures residual work after acceleration. It does not measure percentage saved or all native activity. The stock-profile join counted 1,955 Python code objects in a warmed scenario. 1,063 ended at unsupported argument types, 352 structural rejection and 180 unsupported call shape. No joined code had Tier 3 hits there. The fresh Zig script did record 1,411 Tier 3 hits, with 172 ms compilation. Different import histories and instrumentation matter.

Top stock Python entries include py-evm opcode dispatch (2.34%, unsupported call shape), recursive RLP consume_payload (2.18%, argument types), trie byte expansion (1.89%, generator flags) and its tuple materializer (1.88%, unsupported global tuple). These are exclusive diagnostic CPU shares. Even doubling the last two together predicts only 1.019× within this phase. Memray observed 6.85 million allocator events and 384 MB cumulative positive allocation sizes in one warmed scenario, with 1.43 MB peak tracked live bytes. Events include frees. The 542-sample flame graph and all joins are in the [results directory](../../benchmarks/competitive/results/workload-frontier/).

## Cryptography and encoding

* The stock eth-hash automatic backend selected PyCryptodome. eth-keys selected CoinCurveECCBackend for scalar-to-public-key, signing, verification and recovery via libsecp256k1. Explicit NativeECCBackend uses Python elliptic curve routines. The same public test key and hash produced identical public keys and signatures and rejected verification of the wrong digest. The cryptography control uses OpenSSL 3.5.4 SHA-256.
* Stock RLP and eth-rlp use Python codec and sedes dispatch. Web3 uses eth-abi's Python ABIEncoder and ABIDecoder. eth-account orchestrates EIP-712 hashing, transaction signing, RLP serialization and Keccak. Inspect backends.json for the selected modules and vectors. Epona's existing Tier 1 hooks handle guarded subsets via native/eth_kernels.zig. They do not replace secp256k1.
* Median paired precompiled warm ratios were 26.91× EIP-55, 18.21× simple RLP, 16.71× Ape calldata, 16.42× eth-abi, 1.47× 4 KiB Keccak, 1.27× typed data and 1.21× signed transaction. Nested dynamic tuples measured 0.933× with zero hits. The identical ECC sequence measured 1.00× with Python and 0.99× with coincurve. OpenSSL was 1.00×. The complete mixed process measured 1.004× [0.910,1.086].
* A one-byte uint256 decode raised InsufficientDataBytes in isolation and returned 120 after the Ape round trip in all three modes. The initial assumption of four unconditional exceptions failed. Both histories, failed run and corrected run are archived. Invalid signature length, RLP and transaction decoding were also checked.
* The earlier Zig work already reaches the simple codecs. No evidence here supports a new cryptographic substitution. Known-answer tests, malformed-input equivalence, side-channel analysis and security review would still be required. These measurements provide no security guarantee.

The pinned Ethereum dependency builds stopped on coincurve under 3.14 and safe-pysha3 under PyPy. CinderX and PyPy therefore have no Ape results. See [reproduction and limits](WORKLOAD_FRONTIER.md).

### Provider diagnostics

The additional stock cProfile runs charge exclusive frames to mutually exclusive buckets. On the standalone script, Python code outside import, provider and EVM buckets accounted for 53.1% of profiled CPU, other built-ins 26.5%, EVM and trie modules 9.4%, import machinery 8.8%, file descriptor operations 1.6% and provider modules 0.5%. File descriptor calls reached 7.6% in the wall profile. On the Anvil command, socket and select accounted for 4.3% of profiled wall versus 0.1% of CPU. Child EVM work is outside the parent CPU profile. These buckets use module names and built-in labels. They miss native work inside other calls and cannot resolve exact filesystem or provider latency. Profiling substantially stretches execution. Use raw launcher samples for latency.

### Isolated tiers and retained cache

A separate 56-process follow-up ran the same standalone eth-tester scenario on CPU 0. All states matched the main campaign. Do not combine these medians with the earlier script blocks.

| Mode | Median seconds | Paired stock/mode and 95% interval |
|---|---:|---|
| Stock | 2.379 | 1 |
| Epona import only | 2.382 | 1.020 [0.979,1.061] |
| Tier 1 only | 2.265 | 1.043 [1.028,1.107] |
| Tier 2 only | 2.362 | 1.034 [0.959,1.071] |
| Tier 3 only, precompiled | 2.376 | 1.020 [0.990,1.054] |
| All precompiled | 2.416 | 1.023 [0.975,1.046] |
| All with Zig, empty Epona cache | 2.734 | 0.900 [0.841,0.924] |
| All with Zig, persistent cache | 2.503 | 0.971 [0.951,1.011] |

The retained cache recorded zero hits in block one and two hits in each subsequent block. The median compilation counter fell from 219.68 to 6.98 ms. Only the Tier 1 ablation showed a consistent gain here. These intervals are exploratory, with no correction for multiple comparisons. A dedicated codec-heavy process is a more credible target than accelerating the entire development CLI.
