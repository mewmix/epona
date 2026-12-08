import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "regression_gate", Path(__file__).resolve().parents[1] / "benchmarks" / "regression_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def result(ms=1, hits=10):
    return {
        "workloads": [{"name": "loop", "category": "compute", "expect_native": True,
                       "native_hits": hits, "stock_wall_ms": 10, "accel_wall_ms": ms}],
        "geomean_speedup_transparent_unmodified": 10 / ms,
        "geomean_speedup_all": 10 / ms,
    }


def test_regression_gate_accepts_improvement():
    assert not gate.check(result(), result(0.8), tolerance=0.35)


@pytest.mark.parametrize("candidate", [result(2), result(hits=0),
                                         {"workloads": [], "geomean_speedup_transparent_unmodified": 10,
                                          "geomean_speedup_all": 10}])
def test_regression_gate_rejects_regression(candidate):
    assert gate.check(result(), candidate, tolerance=0.35)
