# Apple M1 diagnostic qualification — c5feead

Archive returned by the user after running the Mac bootstrap on native Apple M1, macOS 27.0.1, CPython 3.12.12, 16 GiB. Commit c5feead7be331b53dda6bb18a6b465de4f54bce6. The archive has exit status 1: native build and all four Mach-O minimum-target checks passed (11.0), 17 focused tests passed, and the full suite reported 286 passed and one failed. The failure is test_live_ethereum_ecosystem_parity_and_uninstall, at the reference eth_utils.to_checksum_address call before Epona installation: eth_hash could find neither pycryptodome nor pysha3. This is a test environment dependency failure, not proof that the Epona Ethereum parity test passes.

364 primary and 72 diagnostic fresh-process samples, all matching digests per case within each panel, zero benchmark failures. All 277 projected calls avoided document materialization. Primary panel: seven blocks, 4096 records, 128 queries, four calls after first. Two diagnostic panels: three blocks, 16 calls after first, at 16/1 and 4096/128.

| Primary case | Stock warm µs | Fused warm µs | Paired warm ratio | Paired process ratio |
|---|---:|---:|---:|---:|
| decode | 1468.469 | 756.667 | 1.9333 | 0.9792 |
| distances | 31999.584 | 234.927 | 135.1130 | 3.3501 |
| grouped_total | 12589.271 | 361.323 | 34.5999 | 1.8838 |

Distances first call 2182.583 µs; admission median 1.8344 ms. Manual fastsimdjson warm 869.031 µs, process 58.278 ms versus fused process 64.362 ms. Decode-only 755.729 µs versus fastsimdjson 642.188 µs.

16-row total diagnostic: stock warm 6.901 µs, candidate-off 6.865 µs, decode-only 6.888 µs, fused fallback 6.961 µs. All disabled and decode-only workers in both diagnostic panels had zero compile triggers; target code was generation-locally rejected. The previous 16-row decode-only four-call mean was 56.886 µs, but different call counts mean this is not a strictly paired before/after ratio. Last-half medians were 6.521, 6.479, 6.458 and 6.583 µs respectively.

4096-row distance phase medians (instrumented, not primary timing):

| Phase | µs |
|---|---:|
| imports | 1492.166 |
| backend_guard | 18.333 |
| normalize_bytecode | 188.417 |
| bindings | 8.459 |
| field_and_polynomial | 30.500 |
| compile_and_verify_witness | 95.750 |
| arena_and_provider | 7.667 |
| match_tail | 2.417 |
| attach | 4.333 |

Import fraction 80.2–81.9% of recorded phases in individual distance workers; 85.4% in total workers. Later steady distance median 229.709 µs versus stock 31594.188 µs, paired 137.5404x. The data support reducing the import dependency graph, not weakening verification or preloading costs without accounting for total process time. Do not claim a full-suite pass.

SHA-256 provenance (original archive and raw JSONL files; local filesystem paths are not included here):

- archive: 7abc7b019c4e3ccb45033638bbf6ec6831924a3212e6604f26b142704e4b6548
- primary: 1afe8d2e115f6f7477e7d3de09841a69021a52521a416128f0ac6bec8bfac376
- diagnostics/16-1: ff8c4d2b5f149e3b255eba3d503b335d27024da7413eeb6215b1229e6d1af6fc
- diagnostics/4096-128: a6bfdf203d6f639a4c3b79dcaa36fbb358661e01e406a1dd74418cb066c0f8df
