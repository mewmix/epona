import pytest

import epona


pytestmark = pytest.mark.skipif(not epona.HOOK_AVAILABLE, reason="requires native hook")


def cubic(start, stop, scale):
    values = []
    for i in range(start, stop, -3):
        values.append(scale * i**3 + i**2)
    return values


def accumulate(n, x, ratio):
    total = 0
    for _ in range(n):
        total += x
        x *= ratio
    return total


def test_scalar_evolution_is_opt_in_and_replays_overflow():
    cases = [
        (cubic, (42, -30, -2)),
        (cubic, (4_000_000, 3_999_990, 80)),
        (accumulate, (20, 3, -2)),
        (accumulate, (70, 1, 2)),
    ]
    expected = [fn(*args) for fn, args in cases]
    for enable in (False, True):
        with epona.install(enable_scalar_evolution=enable, enable_zig_jit=False,
                           enable_tier1=False, enable_tier2=False, hot_threshold=4) as rt:
            for _ in range(5):
                assert [fn(*args) for fn, args in cases] == expected
            opts = {opt for record in rt.stats()["tier3"]["functions"] for opt in record["optimizations"]}
            assert ("strength:newton" in opts) is enable
            assert ("strength:affine_sum" in opts) is enable


def test_analysis_explains_complete_kernel_and_residual_vm():
    def squares(n):
        total = 0
        for i in range(n):
            total += i * i
        return total

    rt = epona.AcceleratorRuntime(epona.AccelConfig(enable_scalar_evolution=True, enable_zig_jit=False))
    complete = rt.analyze(squares, 32)
    assert complete["dispatch_mode"] == "precompiled:core.direct.poly_range_sum"
    assert "constant work" in complete["reason"]
    assert "strength:newton" not in complete["optimizations"]
    partial = rt.tier3.analyze_callable(cubic, (42, -30, -2), inspect_vm=True)
    assert partial["dispatch_mode"] == "ir-vm"
    assert "Residual scalar evolution" in partial["reason"]
    assert partial["vm"]["static_instructions"] == sum(partial["vm"]["static_opcodes"].values())
