"""Default installation and semantic boundary regression tests."""
import dataclasses
import gc
import statistics
import sys

import pytest

import epona

pytestmark = pytest.mark.skipif(
    not (epona.HOOK_AVAILABLE and epona.CORE_AVAILABLE), reason="native build required"
)
py312 = pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="3.12 witnesses")


@pytest.fixture
def no_gc_observer():
    # Generator plans intentionally decline with GC observers installed.
    saved = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = saved


def hits(fn):
    return (epona.hook.code_stats(fn.__code__) or {}).get("hits", 0)


def test_install_defaults_and_statistics_dependency(monkeypatch):
    def ratio(value):
        return 0, 1

    values = [1., 2., 3.] * 400
    expected = statistics.variance(values)
    with epona.install() as rt:
        cfg = rt.config
        assert (cfg.hot_threshold, cfg.loop_threshold, cfg.enable_zig_jit) == (16, 2, True)
        assert not any((cfg.enable_object_vm, cfg.enable_guarded_objects,
                        cfg.enable_experimental_semantics, cfg.enable_incremental,
                        cfg.enable_record_loops, cfg.enable_partial_execution,
                        cfg.enable_networkx_link_prediction))
        assert statistics.variance(values) == expected
        assert rt.stats()["tier1"]["by_kernel_hits"]["statistics._ss"] > 0
        monkeypatch.setattr(statistics._exact_ratio, "__code__", ratio.__code__)
        assert statistics.variance(values) == 0.


@py312
def test_dataclass_helper_code_replacement(monkeypatch):
    @dataclasses.dataclass
    class Item:
        amount: int

    def replacement(obj, factory):
        return 7

    item = Item(10)
    with epona.install() as rt:
        assert dataclasses.asdict(item) == {"amount": 10}
        assert rt.stats()["tier1"]["by_kernel_hits"]["dataclasses.asdict"] > 0
        monkeypatch.setattr(dataclasses._asdict_inner, "__code__", replacement.__code__)
        assert dataclasses.asdict(item) == 7


@py312
def test_default_witness_identity_rebinding_and_side_effects(monkeypatch):
    def maxima(xs, width):
        return [max(xs[i:i+width]) for i in range(len(xs)-width+1)]

    def with_tail(xs, width):
        return [max(xs[i:i+width]) for i in range(len(xs)-width+1)][::-1]

    first, second = int("10000000"), int("10000000")
    values = [first, second, 1, 0] * 512
    expected = with_tail(values, 3)
    with epona.install():
        for _ in range(5):
            assert maxima(values, 3)[0] is first
            assert with_tail(values, 3) == expected
        assert hits(maxima) > 0 and hits(with_tail) == 0
        effects = []
        monkeypatch.setitem(globals(), "max", lambda x: effects.append(x[0]))
        assert maxima(values, 3) == [None] * (len(values) - 2)
        assert effects == values[:-2]


@py312
def test_default_spatial_extremes_and_invalid_rows(no_gc_observer):
    def count(pts, qs, r):
        return [sum((x-p)**2 + (y-q)**2 <= r for x, y in pts) for p, q in qs]

    lo, hi = -(1 << 63), (1 << 63) - 1
    pts, qs = [(lo, hi), (hi, lo)] * 100, [(hi, lo), (lo, hi)] * 40
    with epona.install():
        for _ in range(4):
            assert count(pts, qs, 0) == [100] * len(qs)
        assert hits(count) > 0
        assert count([(lo, lo)], [(hi, hi)], 0) == [0]
        with pytest.raises(ValueError, match="not enough values"):
            count([(1,)], qs, 5)


@py312
def test_default_hamming_and_surrogate_fallback(no_gc_observer):
    def distance(a, b):
        return sum(x != y for x, y in zip(a, b))

    with epona.install():
        for _ in range(5):
            assert distance("ab" * 600, "aa" * 600) == 600
        before = hits(distance)
        assert before > 0
        assert distance("\ud800" * 600, "a" * 600) == 600
        assert hits(distance) == before
        gc.callbacks.append(lambda *_: None)
        assert distance("a" * 600, "b" * 600) == 600
        assert hits(distance) == before


def test_subset_transform_preserves_input_identity():
    zero = int("123456789")
    result = epona.core._subset_zeta_i64([zero, 1])
    assert result is not epona.GUARD_FALLBACK
    assert result[0] is zero and result[1] == zero + 1


@py312
def test_descriptor_probe_does_not_repeat_observable_reads():
    events = []

    class Scale:
        def transform(self, x):
            return x * self.factor

        @property
        def factor(self):
            events.append(1)
            return 3

    def norm(scale, xs):
        return sum(scale.transform(x) ** 2 for x in xs)

    values = list(range(600))
    expected = sum((x * 3) ** 2 for x in values)
    with epona.install(enable_experimental_semantics=True):
        for _ in range(5):
            assert norm(Scale(), values) == expected
    assert len(events) == 5 * len(values)


@py312
def test_small_semantic_inputs_do_not_poison_large_signatures(no_gc_observer):
    def maxima(a, b):
        return [max(a[i:i+b]) for i in range(len(a)-b+1)]

    def distance(a, b):
        return sum(x != y for x, y in zip(a, b))

    def spatial(a, b, r):
        return [sum((x-p)**2 + (y-q)**2 <= r for x, y in a) for p, q in b]

    with epona.install():
        for n in (8, 600):
            for _ in range(20):
                assert maxima([1]*n, 5) == [1]*(n-4)
                assert distance("a"*n, "b"*n) == n
                assert spatial([(1, 1)]*n, [(0, 0)]*50, 5) == [n]*50
            for fn in maxima, distance, spatial:
                assert bool(hits(fn)) == (n == 600)


@py312
@pytest.mark.parametrize("budget,expected", [
    ({"max_compiled_per_process": 2}, 2), ({"max_compile_time_ms": 0}, 0),
])
def test_semantic_plans_obey_process_limits(budget, expected):
    functions = []
    for i in range(10):
        ns = {"__name__": "application"}
        exec(f"def rolling_{i}(a, b): return [max(a[i:i+b]) for i in range(len(a)-b+1)]", ns)
        functions.append(ns[f"rolling_{i}"])
    values = list(range(600))
    with epona.install(**budget):
        for fn in functions:
            for _ in range(4):
                assert fn(values, 4) == values[3:]
        assert sum(hits(fn) > 0 for fn in functions) == expected


def test_cache_separate_manifest_and_binary_limits(tmp_path):
    from epona.tier3.compiler import ZigNativeCompiler, _shared_lib_ext

    compiler = ZigNativeCompiler(epona.AccelConfig(cache_dir=tmp_path, max_cache_entries=3))
    root = compiler._cache_dir
    root.mkdir()
    suffix = _shared_lib_ext()
    for i in range(20):
        compiler._write_manifest(root / f"{i}.json", {"index": i})
        (root / f"test_{i}{suffix}").touch()
        compiler._enforce_cache_limit()
    assert len(list(root.glob("*.json"))) == 3
    assert len(list(root.glob("*" + suffix))) == 3
