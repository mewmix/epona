import pytest

import epona


pytestmark = pytest.mark.skipif(not epona.HOOK_AVAILABLE, reason="requires native hook")


def offset_checksum(values, count):
    total = 0
    for i in range(count):
        if values:
            total += (values[-1] ^ i)
        else:
            total -= i
    return total


def select_text(text, count):
    total = 0
    for i in range(count):
        if not text:
            total += i ^ 5
        else:
            total -= i ^ 7
    return total


def count_nonnul_units(units):
    total = 0
    for unit in units:
        if unit:
            total += 1
    return total


def fresh_buffer(count):
    values = []
    total = 0
    for i in range(count):
        if values:
            total += i ^ 7
        values.append(i)
    return total


def mixed_character_local(text, keep_character):
    total = 0
    for unit in text:
        if keep_character:
            value = unit
        else:
            value = 0
        if value:
            total += 1
    return total


@pytest.fixture
def runtime(tmp_path):
    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                       admission_diagnostics=True, loop_threshold=3, cache_dir=tmp_path) as active:
        yield active


@pytest.mark.parametrize("materialize", [list, tuple, bytes])
def test_guarded_indexing_after_truthiness(runtime, materialize):
    values = materialize([1, 3, 0])
    for _ in range(10):
        assert offset_checksum(values, 9) == 36
    assert runtime.tier3.admission(offset_checksum.__code__)["native_hits"] > 0
    if type(values) is list:
        values.clear()
        assert offset_checksum(values, 9) == -36
        values.append(7)
        assert offset_checksum(values, 9) == 43
    assert offset_checksum(materialize([]), 9) == -36


@pytest.mark.parametrize("values, empty", [("\x00a", ""), (b"\x00a", b"")])
def test_truthiness_for_text_and_bytes(runtime, values, empty):
    for _ in range(10):
        assert select_text(values, 8) == -28
    before = runtime.tier3.admission(select_text.__code__)["native_hits"]
    assert before > 0
    assert select_text(empty, 8) == 28
    assert runtime.tier3.admission(select_text.__code__)["native_hits"] > before
    if type(values) is str:
        assert select_text("é", 8) == -28


@pytest.mark.parametrize("units, expected", [("\x00A\x00", 3), (b"\x00A\x00", 1)])
def test_character_truthiness_differs_from_byte_truthiness(runtime, units, expected):
    for _ in range(10):
        assert count_nonnul_units(units) == expected
    assert runtime.tier3.admission(count_nonnul_units.__code__)["native_hits"] > 0


def test_fresh_list_truthiness(runtime):
    expected = sum(i ^ 7 for i in range(1, 9))
    for _ in range(10):
        assert fresh_buffer(9) == expected
    assert runtime.tier3.admission(fresh_buffer.__code__)["native_hits"] > 0


def test_mutable_and_heterogeneous_representations_fall_back(runtime):
    calls = []

    class NeverTrue(list):
        def __bool__(self):
            calls.append(1)
            return False

    for _ in range(10):
        assert offset_checksum([1, 3, 0], 9) == 36
    assert runtime.tier3.admission(offset_checksum.__code__)["native_hits"] > 0
    assert offset_checksum(NeverTrue([0]), 9) == -36
    assert calls == [1] * 9
    for _ in range(10):
        assert mixed_character_local("\x00A", True) == 2
        assert mixed_character_local("\x00A", False) == 0
    assert runtime.tier3.admission(mixed_character_local.__code__)["native_hits"] == 0
