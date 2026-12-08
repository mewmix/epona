import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "regression_gate", Path(__file__).resolve().parents[1] / "benchmarks" / "regression_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def result(ms=1.0, hits=10):
    return {
        "workloads": [
            {
                "name": "loop",
                "category": "compute",
                "expect_native": True,
                "native_hits": hits,
                "stock_wall_ms": 10.0,
                "accel_wall_ms": ms,
            }
        ],
        "geomean_speedup_transparent_unmodified": 10.0 / ms,
        "geomean_speedup_all": 10.0 / ms,
        "startup": {"startup_overhead_ms": 10.0},
        "guard_overhead": {"delta_ns": 50.0},
        "memory_fused_comprehension_int_50k": {"accel": {"py_traced_peak_bytes": 1024}},
        "coverage_instrumented": {"time_weighted_native_coverage": 0.6},
    }


def test_regression_gate_accepts_improvement():
    assert not gate.check(result(), result(0.8), tolerance=0.35)


@pytest.mark.parametrize("candidate", [result(2.0), result(hits=0), {**result(), "workloads": []}])
def test_regression_gate_rejects_regression(candidate):
    assert gate.check(result(), candidate, tolerance=0.35)


def test_regression_gate_rejects_startup_and_memory_regression():
    candidate = result()
    candidate["startup"]["startup_overhead_ms"] = 40.0
    candidate["memory_fused_comprehension_int_50k"]["accel"]["py_traced_peak_bytes"] = 100_000
    errors = gate.check(result(), candidate, tolerance=0.35)
    assert any("startup" in e for e in errors)
    assert any("traced peak" in e for e in errors)


def test_interleaved_pairs_rejects_persistent_regression():
    bases = [result(1.0), result(1.0), result(1.0)]
    heads = [result(1.40), result(1.38), result(1.42)]
    errors = gate.check_pairs(bases, heads, tolerance=0.35)
    assert any("loop: normalized runtime regressed" in e for e in errors)


def test_interleaved_pairs_tolerates_single_transient_spike():
    bases = [result(1.0), result(1.0), result(1.0)]
    heads = [result(1.55), result(1.02), result(0.99)]
    assert not gate.check_pairs(bases, heads, tolerance=0.35)


def test_interleaved_pairs_never_ignores_lost_native_hits_in_any_run():
    bases = [result(1.0), result(1.0), result(1.0)]
    heads = [result(1.0, hits=10), result(1.0, hits=0), result(1.0, hits=10)]
    errors = gate.check_pairs(bases, heads, tolerance=0.35)
    assert any("lost native execution in candidate[1]" in e for e in errors)
