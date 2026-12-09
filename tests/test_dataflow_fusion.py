"""Differential tests for compiler-free, replay-safe dataflow fusion."""

import json
import sys

import pytest
from hypothesis import given, settings, strategies as st

import epona
from epona import hook
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def summarize(values):
    selected = []
    for value in values:
        if value > 0:
            selected.append(value * 3 - 1)
    return sum(selected), len(selected), sum(selected)


def summarize_rows(rows):
    selected = []
    for row in rows:
        if row["keep"] > 0:
            selected.append(row["v"] * 3 - 1)
    return sum(selected), len(selected)


def count_matches(values, allowed):
    total = 0
    for value in values:
        if value not in allowed:
            continue
        total += 1
    return total


@given(st.lists(st.integers(-2**65, 2**65), max_size=300))
@settings(max_examples=110, deadline=None)
def test_fold_differential(values):
    ref = summarize(values)
    with epona.install(enable_zig_jit=False, loop_threshold=1) as runtime:
        # Prime a stable signature before testing values that can overflow i64.
        assert summarize([1, 2, 3]) == (15, 3, 15)
        assert summarize(values) == ref
        record = next(rec for rec in runtime.stats()["tier3"]["functions"]
                      if rec["qualname"].endswith(".summarize"))
        assert record["tier"] == "tier3-vm"
        assert "fusion:elim_intermediate_list" in record["optimizations"]
        assert hook.code_stats(summarize.__code__)["hits"] >= 1


@given(st.lists(st.integers(-100, 100), max_size=180),
       st.lists(st.integers(-100, 100), max_size=180), st.booleans())
@settings(max_examples=110, deadline=None)
def test_index_membership_differential(values, allowed, as_tuple):
    haystack = tuple(allowed) if as_tuple else allowed
    reference = count_matches(values, haystack)
    warm = tuple(range(100)) if as_tuple else list(range(100))
    with epona.install(enable_zig_jit=False, loop_threshold=1) as runtime:
        assert count_matches(list(range(-300, 300)), warm) == 100
        assert count_matches(values, haystack) == reference
        record = next(rec for rec in runtime.stats()["tier3"]["functions"]
                      if rec["qualname"].endswith(".count_matches"))
        assert record["tier"] == "tier3-vm"
        assert "fusion:membership_index" in record["optimizations"]
        assert hook.code_stats(count_matches.__code__)["hits"] >= 1


def test_membership_fallback_callbacks_and_mutation():
    events = []

    class Observable:
        def __eq__(self, needle):
            events.append(needle)
            if needle == -7:
                raise ValueError("comparison failed")
            return False

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        allowed = list(range(100))
        assert count_matches([-5, -6, 1, 0] * 30, allowed) == 60
        allowed[-1] = Observable()
        with pytest.raises(ValueError, match="comparison failed"):
            count_matches([0, -5, -7, 1], allowed)
        assert events == [-5, -7]
        allowed[-1] = -5
        assert count_matches([-5, -6, 1, 0] * 30, allowed) == 90


def test_decoded_projection_fallback_and_error_order():
    rows = json.loads('[{"keep": 1, "v": 2, "v": 3}, {"keep": 0}, {"keep": 2, "v": 1}]')
    events = []

    class Key:
        def __hash__(self):
            return hash("keep")

        def __eq__(self, other):
            events.append(other)
            return other == "keep"

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        assert summarize_rows(rows) == (10, 2)
        assert hook.code_stats(summarize_rows.__code__)["hits"] >= 1
        assert summarize_rows(rows + [{Key(): 1, "v": 2}]) == (15, 3)
        assert events == ["keep"]
        with pytest.raises(KeyError, match="'v'"):
            summarize_rows(rows + [{"keep": 1}, {Key(): 1, "v": 2}])
        assert events == ["keep"]
        assert summarize_rows(rows + [{"keep": 1, "v": 2**70}]) == (9 + 3 * 2**70, 3)
        with pytest.raises(json.JSONDecodeError):
            summarize_rows(json.loads('[{"keep": 1, "v": 3},]'))


@given(st.lists(st.fixed_dictionaries({}, optional={
    "keep": st.integers(-10, 10), "v": st.integers(-2**66, 2**66),
}), max_size=90))
@settings(max_examples=90, deadline=None)
def test_projection_differential(rows):
    try:
        expected = summarize_rows(rows)
    except KeyError as error:
        expected = error.args
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        assert summarize_rows([{"keep": 1, "v": 300}]) == (899, 1)
        if isinstance(expected[0], str):
            with pytest.raises(KeyError) as caught:
                summarize_rows(rows)
            assert caught.value.args == expected
        else:
            assert summarize_rows(rows) == expected


def test_projection_retains_identity_if_the_value_escapes():
    def expose(rows):
        for row in rows:
            if row["keep"]:
                return abs(row["value"])
        return 0

    def remainder(rows):
        for row in rows:
            if row["keep"]:
                return row["value"] % 2**52
        return 0

    source = json.loads('[{"keep": 1, "value": 1234567890123}]')
    original = remainder(source)
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(2):
            assert expose(source) is source[0]["value"]
            assert (remainder(source) is source[0]["value"]) == (original is source[0]["value"])
        assert hook.code_stats(expose.__code__)["hits"] == 0
        assert hook.code_stats(remainder.__code__)["hits"] == 0


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 709")
def test_inlined_comprehension_preserves_local_and_handler():
    def shadow(values, x):
        selected = [x * 3 for x in values if x > 0]
        return sum(selected), len(selected), x

    def catch(values):
        try:
            return sum([x * 3 for x in values if x > 0])
        except TypeError:
            return -1

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        assert shadow([1, 2, 3], 777) == (18, 3, 777)
        assert hook.code_stats(shadow.__code__)["hits"] >= 1
        assert catch([1] * 20 + [None]) == -1


def test_live_list_alias_falls_back_and_fresh_iteration_observes_mutation():
    def aliased(n):
        values = list(range(n))
        alias = values
        alias.append(42)
        return sum(values)

    def growing(n):
        values = list(range(n))
        total = 0
        for value in values:
            total += value
            if value == 0:
                values.append(5)
        return total

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(2):
            assert aliased(4) == 48
            assert growing(4) == 11
        assert hook.code_stats(aliased.__code__)["hits"] == 0
        assert hook.code_stats(growing.__code__)["hits"] >= 1


def test_inline_generator_builtin_guard_and_fallback(monkeypatch):
    ns = {}
    exec("def total(values):\n    return sum(value * value for value in values if value > 1)\n", ns)
    total = ns["total"]
    events = []

    class Observable:
        def __gt__(self, other):
            events.append(other)
            return False

    data = list(range(50))
    expected = total(data)
    with epona.install(enable_zig_jit=False, loop_threshold=1) as runtime:
        assert total(data) == expected
        assert hook.code_stats(total.__code__)["hits"] >= 1
        assert runtime.stats()["tier3"]["vm_compiled"] >= 1
        assert total(data + [Observable()]) == expected
        assert events == [1]
        monkeypatch.setitem(ns, "sum", lambda iterable: type(iterable).__name__)
        assert total(data) == "generator"
