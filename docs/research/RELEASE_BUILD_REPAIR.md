# Release build repair

The existing main workflow run identified three independent issues. [GitHub Actions run 48468808243](https://github.com/mewmix/epona/actions/runs/48468808243)

- Windows x64 and ARM64 link jobs reported unresolved `__divti3`, `__udivti3`, `__modti3`, and `__umodti3`. The MSVC build now asks Zig to include compiler-rt in the object handed to the MSVC linker. Cross-target Zig builds emitted the four helper definitions. The native matrix remains the end-to-end check for linking against the CPython import libraries and CRT.
- Linux and macOS wheel jobs reached the installed-wheel smoke check and failed its assertion that the bitwise loop would have no native hits. The existing compiler-free VM now supports that loop, so the smoke test verifies its native execution and separately checks a string method that reliably falls back. The installation, version, toolchain absence and no-JIT assertions remain active.
- The empirical gate measured 11.32 ms startup overhead against a 10.63 ms limit. The new app groups eagerly imported annotation-only `typing` and Ape-only `weakref` during default installation. Both imports have been removed from that cold path. In eleven shuffled local process pairs the median install invocation fell from 43.64 ms to 27.88 ms, with a 16.54 ms bare Python median. The workflow's gate thresholds and baseline selection are unchanged. [Local paired startup samples](../../benchmarks/competitive/results/release-startup-repair.json)

The CPython 3.12 Linux wheel was rebuilt and installed in a separate environment. Both existing release smoke commands passed with the compiler removed from the executable path. Focused schema, codec, optimizer and Tier 1 application tests passed. The hosted matrix is the release qualification gate.

All six platform wheel jobs passed on the first branch run. The Linux and Windows 3.12 suites exposed a process-order dependency in the new prepared-sequence integration test. The test now starts a fresh interpreter, asserts native execution and revalidation, and explicitly registers a GC callback to verify fallback. The test isolation leaves the runtime guard and release workflow intact. [First branch run](https://github.com/mewmix/epona/actions/runs/48484127549)

The rerun passed the Linux correctness and empirical performance gate and both Windows native test suites. The empirical job measured 8.36 ms median startup overhead, compared with 17.77 ms for its merge-base control and a 28.99 ms limit. [Rerun on `39d704a`](https://github.com/mewmix/epona/actions/runs/48676986905)
