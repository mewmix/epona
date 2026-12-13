# Apple M1 follow-up validation — 3292d72

Independent user-returned archive for commit 3292d72d6042b553d7db51ea29dfee17cdfb8431, Apple M1 native arm64, 16 GiB, macOS 27.0.1, CPython 3.12.12. Seven paired primary blocks and three paired blocks per scaling fixture. Build succeeded, both extensions loaded, 13 focused tests and 282 full-suite tests passed; three optional-dependency skips (Jinja2/MarkupSafe, Django, eth-utils). Exit 0. All four recorded Mach-O minimums (simdjson.o, json_bridge.o, core, hook) were 11.0, matching the wheel tag. This establishes consistent metadata, not execution on macOS 11.

Audited all 868 unique samples, no worker errors, identical per-case result digests in each panel. 385 projected calls; none materialized Python documents. Source archive SHA-256 b74fee86c4133ed211c82fcf8516c34a22dd270ad4879cc3f3b7f36f731528a8. Raw samples are retained in a separate sanitized archive; the following hashes preserve provenance without local paths.

| Panel | Workers | Projected | Raw samples SHA-256 |
|---|---:|---:|---|
| primary | 364 | 175 | 5982efd5566246bba187af9fdc5ee123a4d79c24a4466ed82e6edf6c46a3b8db |
| 16-1 | 63 | 0 | f4a6474a7a012af2e1cb468840b8fa096c1ad3f743eed9f595131a5b0ccfa0d9 |
| 32-8 | 63 | 30 | 5e248adc8568c8e5b58d24c7e0b242107c42e2be9809d0e940a977d8b3b5d3ed |
| 128-8 | 63 | 30 | a2f3db950265f0be4b15ec825024ffc17e8be7c2575bf9bbb17cf6c8d785628b |
| 512-32 | 63 | 30 | dfb6733fd585add062000d1a99f00e54b9a8d959ecb7e2330f0adc7a10600854 |
| 4096-1 | 63 | 30 | 0db66b68b5638c4006fa724163175beb6860dd26f968ea82c97190ca86c02edf |
| 4096-8 | 63 | 30 | f391fbd0e9803375177bc8bab96bc77b588ea8144d14e8615693f921dbdfb755 |
| 4096-128 | 63 | 30 | ca4fb9f64694f543ecb941c6fb050c4d1c5a0e1fbb292b59eed661e085da26a0 |
| 16384-128 | 63 | 30 | ca6f99db6ef9cc37e8391922a0871be8d7237d6e0f60827e4567ded07a0b2b72 |

## Primary results

| Case | Stock warm µs | Fused warm µs | Paired warm ratio | Process ratio | Admission ms |
|---|---:|---:|---:|---:|---:|
| decode | 1466.479 | 757.042 | 1.9333 | 0.9679 | n/a |
| tiny | 1.302 | 1.344 | 0.9689 | 0.9075 | n/a |
| total | 1557.771 | 245.812 | 6.3549 | 0.9893 | 1.732 |
| squared_total | 1633.125 | 246.958 | 6.6035 | 0.9840 | 1.753 |
| filtered_total | 1567.375 | 282.333 | 5.5515 | 1.0036 | 1.751 |
| grouped_total | 12397.052 | 359.541 | 34.4941 | 1.8606 | 1.836 |
| distances | 31555.614 | 232.636 | 135.6514 | 3.3775 | 1.815 |

Cold distance first call 2188.750 µs, versus 2210.291 µs in the prior independently timed run. That 1% difference is not evidence of meaningful improvement.

## Distance scaling

| Rows | Queries | Stock warm µs | Fused warm µs | Paired warm ratio | Process ratio |
|---:|---:|---:|---:|---:|---:|
| 16 | 1 | 8.208 | 8.250 | 0.9862 | 0.9008 |
| 32 | 8 | 28.281 | 9.583 | 2.9609 | 0.8688 |
| 128 | 8 | 105.541 | 15.312 | 6.8755 | 0.8748 |
| 512 | 32 | 1155.614 | 37.698 | 30.6547 | 0.9847 |
| 4096 | 1 | 1698.208 | 230.636 | 7.3430 | 1.0066 |
| 4096 | 8 | 3343.490 | 230.573 | 14.4859 | 1.1407 |
| 4096 | 128 | 31588.604 | 233.198 | 135.4583 | 3.3330 |
| 16384 | 128 | 127134.427 | 916.094 | 139.0207 | 9.5401 |

## Admission penalty and next measurement

The small total control shows a penalty in candidate-off **and** decode-only, with zero native math hits. At 16 rows: stock 7.354 µs, candidate-off 55.104 µs, decode 56.886 µs, fused (fallback) 7.646 µs. The first decode-only call is 15.000 µs; therefore the measured four-call warm mean is not a true steady-state measure. At 32 rows candidate-off is 62.313 µs and decode is 58.083 µs, vs stock 13.125 µs. At 128 rows candidate-off 97.365 µs and decode 75.750 µs vs stock 49.490 µs.

Source inspection identifies a plausible causal path: the generic generator screen allows enclosing JSON reductions even with fusion disabled, and loop threshold 2 invokes general compilation, which cannot lower this region. A generation-local rejection before that callback has been implemented in follow-up commit 2f3df8a; the new diagnostic panel must validate the attribution and improvement. This is not proof of the native fix's performance. The local dev29 CPython 3.13 control did not reproduce a persistent post-warm penalty, but is a different version and build. Do not change profitability thresholds from four-call averages alone. The next panel measures all early invocations and genuine later steady state, as well as phase-level cold admission. Materialization and numeric semantics remain untouched.

Sanitized archive SHA-256 bba5ef24f9454bb7ce9b3e5ced5dcd22ae5f45b0bb668ac7f8a886498f6f3d2f.
