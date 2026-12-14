"""Strict semantic correctness, guard invalidation, overflow, exception, aliasing, and multithreading tests."""

from __future__ import annotations

import builtins
import concurrent.futures
import math
import sys

import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_integer_overflow_arbitrary_precision_parity():
    def arith_mix(a, b):
        x = a + b
        y = a * b
        return x - y

    def pow_fn(a, b):
        return a ** b

    cases = [
        (10, 20),
        (2**62, 2**62),  # i64 add overflow -> must deopt to Python bigint
        (2**40, 2**40),  # i64 mul overflow -> must deopt to Python bigint
        (-(2**63), -1),
        (10**30, 10**30),
    ]
    with epona.install(hot_threshold=2, loop_threshold=2):
        for a, b in cases * 3:
            assert arith_mix(a, b) == (a + b) - (a * b)
            assert type(arith_mix(a, b)) is int
        for a, b in [(2, 10), (2, 100), (2, -3), (0, 0), (-3, 5)] * 3:
            assert pow_fn(a, b) == a ** b
            assert type(pow_fn(a, b)) is type(a ** b)


def test_floor_div_mod_and_zero_division_parity():
    def divmod_sum(a, b):
        return (a // b) + (a % b)

    def fdiv(a, b):
        return a / b

    pairs = [(7, 3), (-7, 3), (7, -3), (-7, -3), (-6, 3), (0, 5), (-(2**63), -1)]
    with epona.install(hot_threshold=2, loop_threshold=2):
        for a, b in pairs * 3:
            assert divmod_sum(a, b) == (a // b) + (a % b)
            assert fdiv(a, b) == a / b

        with pytest.raises(ZeroDivisionError):
            divmod_sum(10, 0)
        with pytest.raises(ZeroDivisionError):
            fdiv(10, 0)


def test_math_domain_and_index_error_parity():
    def safe_sqrt(x):
        return math.sqrt(x)

    def pick(xs, idx):
        return xs[idx]

    def range_sum(start, stop, step):
        s = 0
        for i in range(start, stop, step):
            s += i
        return s

    with epona.install(hot_threshold=2, loop_threshold=2):
        for _ in range(5):
            assert safe_sqrt(16.0) == 4.0
            assert pick([10, 20, 30], -1) == 30
            assert range_sum(10, 0, -2) == sum(range(10, 0, -2))

        with pytest.raises(ValueError):
            safe_sqrt(-1.0)
        with pytest.raises(IndexError):
            pick([10, 20, 30], 5)
        with pytest.raises(IndexError):
            pick([10, 20, 30], -4)
        with pytest.raises(ValueError):
            range_sum(0, 10, 0)


def test_recursion_error_parity():
    def countdown(n):
        if n <= 0:
            return 0
        return 1 + countdown(n - 1)

    with epona.install(hot_threshold=2, loop_threshold=2):
        for _ in range(5):
            assert countdown(20) == 20
        # Importing py_ecc (e.g. via an auto-loaded plugin) raises this to 100000.
        original_limit = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(1000)
            with pytest.raises(RecursionError):
                countdown(2000)
        finally:
            sys.setrecursionlimit(original_limit)


def test_no_reexecution_after_external_mutation():
    """Functions that mutate externally visible lists must NOT be specialized if deopt could replay."""
    def mutate_then_div(xs, d):
        xs[0] = xs[0] + 1
        return xs[0] // d

    rep = epona.analyze(mutate_then_div, [1, 2], 1)
    assert rep["eligible"] is False

    with epona.install(hot_threshold=1, loop_threshold=1):
        arr = [10, 20]
        assert mutate_then_div(arr, 2) == 5
        assert arr[0] == 11
        with pytest.raises(ZeroDivisionError):
            mutate_then_div(arr, 0)
        # Exactly one mutation happened, never re-executed!
        assert arr[0] == 12


def test_builtin_shadowing_invalidation():
    ns: dict = {}
    exec(
        "def my_len_plus(xs):\n"
        "    return len(xs) + 1\n",
        ns,
    )
    fn = ns["my_len_plus"]
    with epona.install(hot_threshold=2, loop_threshold=2):
        for _ in range(5):
            assert fn([1, 2, 3]) == 4
        # Shadow `len` in module globals -> guard MUST invalidate!
        ns["len"] = lambda x: 100
        assert fn([1, 2, 3]) == 101


def test_bool_vs_int_strict_return_type_parity():
    def add_one(x):
        return x + 1

    with epona.install(hot_threshold=2, loop_threshold=2):
        for _ in range(5):
            r = add_one(5)
            assert r == 6 and type(r) is int
        # bool argument must not silently break int semantics
        rb = add_one(True)
        assert rb == 2 and type(rb) is int


def test_multithreaded_gil_free_correctness():
    def heavy_pi(n):
        s = 0.0
        sign = 1.0
        for i in range(n):
            s += sign / (2.0 * i + 1.0)
            sign = -sign
        return 4.0 * s

    ref = heavy_pi(50000)
    with epona.install(hot_threshold=2, loop_threshold=2):
        # Warm & compile once before parallel dispatch
        assert heavy_pi(50000) == ref
        assert heavy_pi(50000) == ref
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(heavy_pi, 50000) for _ in range(16)]
            results = [f.result() for f in futs]
        assert all(r == ref for r in results)


def test_builtin_sum_and_loop_have_distinct_float_semantics():
    def builtin_sum(xs):
        return sum(xs)

    def loop(xs):
        total = 0.0
        for x in xs:
            total += x
        return total

    def adjusted(xs):
        total = 11.0
        for x in xs:
            total += x
        return total * 2

    vals = [1e16, 1.0, -1e16]
    stock_sum = sum(vals)
    if sys.version_info >= (3, 12):
        assert stock_sum == 1.0
    with epona.install(hot_threshold=1, loop_threshold=1):
        assert builtin_sum(vals) == stock_sum
        assert loop(vals) == 0.0
        assert adjusted([2., 3.]) == 32.0
        assert epona.hook.code_stats(loop.__code__)["hits"] > 0
        assert epona.hook.code_stats(adjusted.__code__)["hits"] > 0
        assert type(builtin_sum([])) is int
        assert type(loop([])) is float

    def pick(xs):
        return xs[-1]

    with epona.install(hot_threshold=1):
        assert pick([2.0]) == 2.0
        assert epona.hook.code_stats(pick.__code__)["hits"] > 0
        big = 2**72 + 1
        got = pick([1.0] * 20 + [big])
        assert type(got) is int and got == big


def test_float_divmod_native_results():
    def pair(a, b):
        return a // b, a % b

    samples = [(1., 0.1), (0., -3.), (-0., 3.), (2., float("inf")),
               (float("inf"), 2.), (float("nan"), -1.)]
    expected = [pair(*ab) for ab in samples]
    with epona.install(hot_threshold=1):
        for ab, ref in zip(samples, expected):
            got = pair(*ab)
            assert [v.hex() for v in got] == [v.hex() for v in ref]
        assert epona.hook.code_stats(pair.__code__)["hits"] >= len(samples)


def test_inlined_leaf_code_replacement_and_rebinding():
    ns = {}
    exec("def cost(x): return x * 3 + 1\n"
         "def total(n):\n s = 0\n for i in range(n): s += cost(i)\n return s\n", ns)
    total = ns["total"]
    with epona.install(loop_threshold=1) as rt:
        assert total(100) == 14950
        assert epona.hook.code_stats(total.__code__)["hits"] == 1
        assert any("inline:scalar_leaf:1" in f["optimizations"]
                   for f in rt.stats()["tier3"]["functions"])
        ns["cost"].__code__ = (lambda x: x - 2).__code__
        assert total(100) == 4750
        ns["cost"] = lambda x: 2
        assert total(100) == 200


def test_math_attribute_guard_and_trace_events(monkeypatch):
    import sys

    def root(x):
        return math.sqrt(x)

    with epona.install(hot_threshold=1):
        assert root(4.) == 2.
        assert epona.hook.code_stats(root.__code__)["hits"] == 1
        seen = []
        def trace(frame, event, arg):
            if frame.f_code is root.__code__:
                seen.append(event)
            return trace
        sys.settrace(trace)
        try:
            assert root(9.) == 3.
        finally:
            sys.settrace(None)
        assert "call" in seen and "return" in seen
        monkeypatch.setattr(math, "sqrt", lambda x: 42)
        assert root(4.) == 42


def test_compiler_free_float_boundaries(monkeypatch):
    from epona.tier3 import compiler

    # Exercise the VM even on machines with ziglang installed.
    monkeypatch.setattr(compiler, "find_zig_executable", lambda: None)

    def quotient(a, b):
        return a // b, a % b

    def divide(a, b):
        return a / b

    def less(a, b):
        return a < b

    def convert(x):
        return int(x)

    values = [0., -0., 1., -3., math.inf, -math.inf, math.nan, 5e-324, -5e-324,
              sys.float_info.min, sys.float_info.max]
    samples = [(421921819685.27045, 1.5661471693233366)]
    samples.extend((a, b) for a in values for b in values if b)
    expected = [(tuple(x.hex() for x in quotient(a, b)), divide(a, b).hex(), less(a, b))
                for a, b in samples]
    with epona.install(hot_threshold=1, enable_disk_cache=False) as runtime:
        for (a, b), (pair, ratio, order) in zip(samples, expected):
            assert tuple(x.hex() for x in quotient(a, b)) == pair
            assert divide(a, b).hex() == ratio
            assert less(a, b) is order
        for zero in (0., -0.):
            for fn in (divide, quotient):
                with pytest.raises(ZeroDivisionError):
                    fn(-1., zero)
        for x in values:
            if math.isfinite(x):
                assert convert(x) == int(x)
            else:
                with pytest.raises(ValueError if math.isnan(x) else OverflowError):
                    convert(x)
        assert epona.hook.code_stats(quotient.__code__)["hits"] == len(samples)
        assert any(row["tier"] == "tier3-vm" and row["qualname"].endswith(".quotient")
                   for row in runtime.stats()["tier3"]["functions"])
