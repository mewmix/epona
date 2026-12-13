"""Tests for Campaign B (research/adaptive-execution-coverage):
1. Recursive nested EVM ABI encoding/decoding + flat codec preservation.
2. Unsuccessful admission & call-shape interception backoff (without premature unhook).
3. Prefix scans, tree range queries, monoid reductions, relational group-by, and fused materialization.
"""

from __future__ import annotations

import random
import pytest

import epona
from epona.native_loader import GUARD_FALLBACK, core, hook


# =========================================================================
# 1. Recursive Nested EVM ABI Encoding / Decoding
# =========================================================================

def test_nested_abi_tuple_array_roundtrip():
    """Verify nested `(uint256,uint256[])[]` and deeper compound types in _epona_core."""
    types = ["(uint256,uint256[])[]"]
    val = [
        (1, [10, 20, 30]),
        (2, []),
        (2**200 + 7, [0, 2**256 - 1, 42]),
    ]
    encoded = core.try_abi_encode(types, [val])
    assert encoded is not GUARD_FALLBACK
    assert isinstance(encoded, bytes)
    assert len(encoded) % 32 == 0

    decoded = core.try_abi_decode(types, encoded, 1, 1, None, None, None)
    assert decoded is not GUARD_FALLBACK
    expected = (
        (
            (1, (10, 20, 30)),
            (2, ()),
            (2**200 + 7, (0, 2**256 - 1, 42)),
        ),
    )
    assert decoded == expected


def test_nested_abi_deep_mixed_types():
    types = ["(address,(uint256,bytes)[])[]", "((int64,string),bool[2])[]", "uint256[][]"]
    addr = "0x000000000000000000000000000000000000dEaD"
    vals = [
        [(addr, [(7, b"\x01\x02\x03"), (99, b"")]), (addr, [])],
        [(((-123456789), "hello-epona"), (True, False)), ((0, ""), (False, True))],
        [[1, 2], [], [3, 4, 5]],
    ]
    encoded = core.try_abi_encode(types, vals)
    assert encoded is not GUARD_FALLBACK
    decoded = core.try_abi_decode(types, encoded, 1, 1, None, None, None)
    assert decoded is not GUARD_FALLBACK
    assert decoded[0][0][0].lower() == addr.lower()
    assert decoded[0][0][1] == ((7, b"\x01\x02\x03"), (99, b""))
    assert decoded[0][1][1] == ()
    assert decoded[1] == (((-123456789, "hello-epona"), (True, False)), ((0, ""), (False, True)))
    assert decoded[2] == ((1, 2), (), (3, 4, 5))


def test_nested_abi_static_array_of_tuples_and_malformed_fallback():
    types = ["(uint256,bytes32)[2]"]
    b1 = b"\xaa" * 32
    b2 = b"\xbb" * 32
    vals = [[(11, b1), (22, b2)]]
    encoded = core.try_abi_encode(types, vals)
    assert encoded is not GUARD_FALLBACK
    decoded = core.try_abi_decode(types, encoded, 1, 1, None, None, None)
    assert decoded == (((11, b1), (22, b2)),)

    # Truncated buffer must conservatively return GUARD_FALLBACK without raising
    assert core.try_abi_decode(types, encoded[:-4], 1, 1, None, None, None) is GUARD_FALLBACK
    # Wrong static array length must return GUARD_FALLBACK
    assert core.try_abi_encode(types, [[(11, b1)]]) is GUARD_FALLBACK

    # Existing flat ABI fast path must remain intact
    flat_enc = core.try_abi_encode(["uint256", "address", "bytes"], [42, "0x" + "11" * 20, b"abc"])
    assert flat_enc is not GUARD_FALLBACK
    flat_dec = core.try_abi_decode(["uint256", "address", "bytes"], flat_enc, 1, 1, None, None, None)
    assert flat_dec is not GUARD_FALLBACK
    assert flat_dec[0] == 42 and flat_dec[2] == b"abc"


# =========================================================================
# 2. Unsuccessful Admission & Call-Shape Interception Backoff
# =========================================================================

def test_call_shape_backoff_unhooks_and_preserves_warmup_positional():
    def default_only_hot(dt, n, scale=2, bias=1):
        s = 0
        for i in range(n):
            s += i * scale + bias
        return s + dt

    def warmup_then_positional(a, b=10):
        s = 0
        for i in range(a):
            s += i + b
        return s

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        # Repeated default-arg calls (nargs != co_argcount, like nbody.advance)
        for _ in range(40):
            assert default_only_hot(1, 5) == 26
        # Must remain semantically exact and have zero native hits
        st_def = hook.code_stats(default_only_hot.__code__)
        assert st_def["hits"] == 0

        # Single warm-up default call followed by hot positional calls must STILL specialize!
        assert warmup_then_positional(5) == 60
        for _ in range(10):
            assert warmup_then_positional(100, 3) == sum(i + 3 for i in range(100))
        st_pos = hook.code_stats(warmup_then_positional.__code__)
        assert st_pos["hits"] > 0


def test_rejected_signature_backoff_after_threshold():
    def always_unsupported(x):
        s = 0
        for i in x:
            s += i
        return s

    class CustomSeq:
        def __iter__(self):
            return iter((1, 2, 3))

    seq = CustomSeq()
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        for _ in range(80):
            assert always_unsupported(seq) == 6
        st = hook.code_stats(always_unsupported.__code__)
        assert st["hits"] == 0
        assert st["state"] == 2  # STATE_BLACKLISTED after 64 rejected-signature retries


# =========================================================================
# 3. Prefix Scans, Tree Range Queries, Monoids, Group-By, Fused Materialization
# =========================================================================

def test_direct_scan_relational_kernels_and_edge_cases():
    xs = [3, -5, 12, 0, -2, 19, 4]
    assert core._prefix_scan_i64(xs, 0) == [3, -2, 10, 10, 8, 27, 31]
    assert core._prefix_scan_i64(xs, 1) == [3, 3, 12, 12, 12, 19, 19]
    assert core._prefix_scan_i64(xs, 2) == [3, -5, -5, -5, -5, -5, -5]
    # Empty list: prefix_sum returns [], prefix_max/min return GUARD_FALLBACK
    assert core._prefix_scan_i64([], 0) == []
    assert core._prefix_scan_i64([], 1) is GUARD_FALLBACK
    assert core._prefix_scan_i64([], 2) is GUARD_FALLBACK
    # Overflow / bool / float fallback
    assert core._prefix_scan_i64([2**62, 2**62], 0) is GUARD_FALLBACK
    assert core._prefix_scan_i64([True, 1], 0) is GUARD_FALLBACK
    assert core._prefix_scan_i64([1.0, 2.0], 0) is GUARD_FALLBACK

    # Range queries (including negative bounds, clamped bounds, empty sum vs empty min)
    qs = [(0, 3), (2, 7), (-3, 7), (4, 4), (-100, 100)]
    assert core._range_queries_i64(xs, qs, 0) == [sum(xs[a:b]) for a, b in qs]
    nonempty_qs = [(0, 3), (2, 7), (-3, 7), (1, 2), (-100, 100)]
    assert core._range_queries_i64(xs, nonempty_qs, 1) == [min(xs[a:b]) for a, b in nonempty_qs]
    assert core._range_queries_i64(xs, nonempty_qs, 2) == [max(xs[a:b]) for a, b in nonempty_qs]
    assert core._range_queries_i64(xs, [(4, 4)], 1) is GUARD_FALLBACK

    # Monoids
    assert core._monoid_reduce_i64([2, -3, 5, 7], 0) == -210
    assert core._monoid_reduce_i64([2**40, 2**40], 0) is GUARD_FALLBACK
    assert core._monoid_reduce_i64([12, 7, 3, -9], 1) == (12 ^ 7 ^ 3 ^ -9)

    # Group-by preserves exact insertion order
    rows = [(5, 10), (-2, 3), (5, -4), (99, 1), (-2, 7), (0, 8)]
    gsum = core._groupby_i64(rows, 0)
    assert gsum == {5: 6, -2: 10, 99: 1, 0: 8}
    assert list(gsum.items()) == [(5, 6), (-2, 10), (99, 1), (0, 8)]

    keys = [9, 1, 9, -3, 1, 9, 4]
    gcnt = core._groupby_i64(keys, 1)
    assert list(gcnt.items()) == [(9, 3), (1, 2), (-3, 1), (4, 1)]

    # Fused filter-map and zip-affine
    assert core._fused_filter_map_i64(xs, 3, 5, 1, 0) == [3 * x + 5 for x in xs if x > 0]
    assert core._fused_filter_map_i64(xs, 2, -1, 0, 0) == [2 * x - 1 for x in xs]
    ys = [10, 20, 30, 40]
    assert core._fused_zip_affine_i64(xs, ys, 2, -3, 7) == [2 * x - 3 * y + 7 for x, y in zip(xs, ys)]


def test_tier3_automatic_scan_tree_relational_and_fused_materialization():
    rng = random.Random(2026)
    xs = [rng.randint(-1000, 1000) for _ in range(512)]
    ys = [rng.randint(-1000, 1000) for _ in range(512)]
    qs = [(rng.randint(0, 250), rng.randint(251, 512)) for _ in range(128)]
    rows = [(rng.randint(-30, 30), rng.randint(-100, 100)) for _ in range(512)]

    def prefix_sum(seq):
        out = []
        acc = 0
        for x in seq:
            acc += x
            out.append(acc)
        return out

    def prefix_max(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x > acc:
                acc = x
            out.append(acc)
        return out

    def range_sums(arr, queries):
        return [sum(arr[lo:hi]) for lo, hi in queries]

    def range_mins(arr, queries):
        return [min(arr[lo:hi]) for lo, hi in queries]

    def range_maxs(arr, queries):
        return [max(arr[lo:hi]) for lo, hi in queries]

    def xor_all(seq):
        acc = 0
        for x in seq:
            acc ^= x
        return acc

    def prod_all(seq):
        acc = 1
        for x in seq:
            acc *= x
        return acc

    def groupby_sum(pairs):
        out = {}
        for k, v in pairs:
            out[k] = out.get(k, 0) + v
        return out

    def groupby_count(seq):
        out = {}
        for k in seq:
            out[k] = out.get(k, 0) + 1
        return out

    def filter_map(seq):
        return [3 * x + 5 for x in seq if x > 100]

    def zip_affine(a, b):
        return [2 * x + 3 * y + 1 for x, y in zip(a, b)]

    # Reference outputs on stock Python
    ref_psum = prefix_sum(xs)
    ref_pmax = prefix_max(xs)
    ref_rsum = range_sums(xs, qs)
    ref_rmin = range_mins(xs, qs)
    ref_rmax = range_maxs(xs, qs)
    ref_xor = xor_all(xs)
    small_prod_xs = [1] * 480 + [2, -3, 5] + [1] * 29
    ref_prod = prod_all(small_prod_xs)
    ref_gsum = list(groupby_sum(rows).items())
    ref_gcnt = list(groupby_count(xs).items())
    ref_fmap = filter_map(xs)
    ref_zmap = zip_affine(xs, ys)

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(3):
            assert prefix_sum(xs) == ref_psum
            assert prefix_max(xs) == ref_pmax
            assert range_sums(xs, qs) == ref_rsum
            assert range_mins(xs, qs) == ref_rmin
            assert range_maxs(xs, qs) == ref_rmax
            assert xor_all(xs) == ref_xor
            assert prod_all(small_prod_xs) == ref_prod
            assert list(groupby_sum(rows).items()) == ref_gsum
            assert list(groupby_count(xs).items()) == ref_gcnt
            assert filter_map(xs) == ref_fmap
            assert zip_affine(xs, ys) == ref_zmap

        for fn in (prefix_sum, prefix_max, range_sums, range_mins, range_maxs,
                   xor_all, prod_all, groupby_sum, groupby_count, filter_map, zip_affine):
            st = hook.code_stats(fn.__code__)
            assert st["hits"] >= 3, f"{fn.__name__} expected >=3 native hits, got {st}"

        # Conservative semantic fallbacks:
        # 1. prefix_max([]) must still raise IndexError
        with pytest.raises(IndexError):
            prefix_max([])
        # 2. range_mins on empty slice must still raise ValueError
        with pytest.raises(ValueError):
            range_mins(xs, [(5, 5)])
        # 3. overflow in prod_all falls back to exact Python bigint
        big_in = [10**6] * 10
        assert prod_all(big_in) == 10**60
        # 4. float input falls back cleanly
        assert prefix_sum([1.5, 2.5, 3.0]) == [1.5, 4.0, 7.0]
        # 5. non-int keys in groupby_sum fall back cleanly
        assert groupby_sum([("a", 2), ("b", 3), ("a", 4)]) == {"a": 6, "b": 3}


def test_scan_relational_builtin_shadowing_invalidates_guard():
    ns = {}
    exec(
        "def rsums(xs, qs):\n"
        "    return [sum(xs[lo:hi]) for lo, hi in qs]\n",
        ns,
    )
    rsums = ns["rsums"]
    xs = list(range(256))
    qs = [(0, 100)] * 64
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        assert rsums(xs, qs) == [4950] * 64
        assert hook.code_stats(rsums.__code__)["hits"] >= 1
        # Shadow builtin `sum` in module globals -> guard MUST invalidate immediately!
        ns["sum"] = lambda s: -999
        assert rsums(xs, qs) == [-999] * 64
