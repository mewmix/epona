import sys
import types

import pytest

import epona


pytestmark = pytest.mark.skipif(not epona.HOOK_AVAILABLE, reason="requires native hook")


def bitwise(n):
    total = 0
    for i in range(n):
        total += i ^ 7
    return total


def unsupported_attr(values):
    for value in values:
        return value.no_native_layout
    return None


def untyped_input(values):
    for value in values:
        return value
    return None


def reduction(values):
    total = 0
    for value in values:
        total += value
    return total


FACTOR = 3
LOOKUP = (5, 7)


def guarded_loop(n):
    total = 0
    for i in range(n):
        total += (i ^ 7) * FACTOR
    return total


def unsupported_global_lookup(n):
    total = 0
    for i in range(n):
        total += LOOKUP[i & 1]
    return total


def tiny_jit(value):
    return value + 2


def test_audit_separates_admission_stages(tmp_path):
    unseen = compile("pass", "not-executed.py", "exec")
    excluded = types.FunctionType(bitwise.__code__.replace(co_filename="excluded.py"), {"__name__": "opaque_lib"})
    with epona.install(admission_diagnostics=True, enable_tier1=False, enable_tier2=False,
                       enable_zig_jit=False, loop_threshold=4, hot_threshold=6,
                       excluded_module_prefixes=("opaque_lib",), cache_dir=tmp_path) as runtime:
        assert runtime.tier3.admission(unseen)["stage"] == "never_considered"
        assert bitwise(10) == 57
        cold = runtime.tier3.admission(bitwise.__code__)
        assert cold["stage"] == "below_hotness_threshold" and cold["threshold"] == 4
        if sys.version_info >= (3, 12):
            assert excluded(10) == 57
            assert runtime.tier3.admission(excluded.__code__)["stage"] == "excluded_module"
        assert unsupported_attr([]) is None
        static = runtime.tier3.admission(unsupported_attr.__code__)
        assert static["stage"] == "structural_rejection" and static["static_reason"] == "attribute"
        assert static["attribute"] == "no_native_layout"
        value = object()
        for _ in range(8):
            assert untyped_input([value]) is value
            assert bitwise(10) == 57
            assert reduction([1, 2, 3]) == 6
            assert unsupported_global_lookup(4) == 24
        rejected = runtime.tier3.admission(untyped_input.__code__)
        assert rejected["stage"] == "unsupported_argument_types"
        assert "compile_triggered" not in rejected["events"]
        global_lookup = runtime.tier3.admission(unsupported_global_lookup.__code__)
        assert global_lookup["stage"] == "unsupported_global_binding"
        assert "compile_triggered" in global_lookup["events"]
        vm = runtime.tier3.admission(bitwise.__code__)
        assert vm["stage"] == "native_execution" and any(r["tier"] == "tier3-vm" for r in vm["specialization"])
        direct = runtime.tier3.admission(reduction.__code__)
        assert direct["native_hits"] > 0 and "compile_triggered" not in direct["events"]
    assert epona.hook.admission_status(bitwise.__code__) is None


def test_audit_reports_guard_failure_and_unprofitable_compile(tmp_path, monkeypatch):
    with epona.install(admission_diagnostics=True, enable_tier1=False, enable_tier2=False,
                       enable_zig_jit=False, loop_threshold=2, cache_dir=tmp_path) as runtime:
        for _ in range(6):
            assert guarded_loop(10) == 171
        assert runtime.tier3.admission(guarded_loop.__code__)["native_hits"] > 0
        monkeypatch.setattr(sys.modules[__name__], "FACTOR", 5)
        assert guarded_loop(10) == 285
        assert "dependency_guard_failed" in runtime.tier3.admission(guarded_loop.__code__)["events"]

    with epona.install(admission_diagnostics=True, enable_tier1=False, enable_tier2=False,
                       enable_disk_cache=False, hot_threshold=16, cache_dir=tmp_path) as runtime:
        for i in range(18):
            assert tiny_jit(i) == i + 2
        report = runtime.tier3.admission(tiny_jit.__code__)
        assert report["stage"] == "unprofitable"
        assert "compile_triggered" in report["events"]
