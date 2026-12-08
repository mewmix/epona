"""Property-based Hypothesis tests and randomized differential fuzzing vs stock CPython."""

from __future__ import annotations

import binascii
import math
import random

import jsonschema
import pytest
from hypothesis import given, settings, strategies as st

import zigaccel
from zigaccel.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE
from zigaccel.verifier import verify_callable_parity

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


@given(
    a=st.one_of(st.integers(-10**25, 10**25), st.floats(-1e6, 1e6, allow_nan=False, allow_infinity=False)),
    b=st.one_of(st.integers(-10**25, 10**25), st.floats(-1e6, 1e6, allow_nan=False, allow_infinity=False)),
)
@settings(max_examples=80, deadline=None)
def test_hypothesis_arithmetic_parity(a, b):
    def f(x, y):
        return (x + y) * 2 - (x - y)

    stock = f(a, b)
    with zigaccel.install(hot_threshold=1, loop_threshold=1):
        got = f(a, b)
    assert type(got) is type(stock)
    assert got == stock


def test_differential_fuzz_tier3_suite():
    def poly_loop(xs, threshold):
        total = 0.0
        for x in xs:
            if x > threshold:
                total += x * 1.5 - 0.25
        return total

    def int_pipeline(n, m):
        s = 0
        for i in range(n):
            if i % m == 0:
                s += i * i
        return s

    rng = random.Random(2026)
    poly_cases = []
    for _ in range(300):
        kind = rng.randrange(5)
        if kind < 3:
            xs = [rng.uniform(-100.0, 100.0) for _ in range(rng.randint(0, 40))]
            poly_cases.append((xs, rng.uniform(-50.0, 50.0)))
        elif kind == 3:
            xs = [rng.randint(-50, 50) for _ in range(rng.randint(0, 30))]
            poly_cases.append((xs, rng.randint(-20, 20)))
        else:
            # Mixed / malformed inputs exercising guard fallbacks & exact exceptions
            poly_cases.append(([1.0, "bad"], 0.0))

    int_cases = []
    for _ in range(300):
        n = rng.choice([-5, 0, 1, 10, 50, 200])
        m = rng.choice([-3, -1, 0, 1, 2, 3, 7])
        int_cases.append((n, m))
    # Add overflow case
    int_cases.append((10**6, 1))

    m1 = verify_callable_parity(
        poly_loop,
        poly_cases,
        accel_context=zigaccel.AcceleratorRuntime(zigaccel.AccelConfig(hot_threshold=2, loop_threshold=2)),
    )
    assert m1 == [], f"Parity mismatches in poly_loop: {m1[:3]}"

    m2 = verify_callable_parity(
        int_pipeline,
        int_cases,
        accel_context=zigaccel.AcceleratorRuntime(zigaccel.AccelConfig(hot_threshold=2, loop_threshold=2)),
    )
    assert m2 == [], f"Parity mismatches in int_pipeline: {m2[:3]}"


def test_differential_fuzz_tier1_binascii_and_tier2_jsonschema():
    rng = random.Random(1337)
    # 1,000 valid + malformed hex inputs
    hex_inputs = []
    bad_chars = ("g", "G", "z", " ", "\x00", "é")
    for _ in range(1000):
        if rng.random() < 0.6:
            raw = rng.randbytes(rng.randint(0, 64))
            h = raw.hex()
            if rng.random() < 0.3:
                h = h.upper()
            hex_inputs.append(h if rng.random() < 0.5 else h.encode("ascii"))
        else:
            choice = rng.randrange(4)
            if choice == 0:
                hex_inputs.append("0x" + rng.randbytes(8).hex())
            elif choice == 1:
                hex_inputs.append("abc")
            elif choice == 2:
                hex_inputs.append("dead" + rng.choice(bad_chars) + "eef")
            else:
                hex_inputs.append(1234)

    stock_out = []
    for inp in hex_inputs:
        try:
            stock_out.append((True, binascii.unhexlify(inp)))
        except Exception as e:
            stock_out.append((False, type(e)))

    with zigaccel.install(enable_tier1=True, enable_tier2=False, enable_tier3=False):
        for inp, expected in zip(hex_inputs, stock_out):
            try:
                got = (True, binascii.unhexlify(inp))
            except Exception as e:
                got = (False, type(e))
            assert got == expected, f"Mismatch on {inp!r}: {got} != {expected}"

    # 1,000 valid + adversarial JSON Schema inputs
    schema = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "minimum": 0, "maximum": 500},
            "name": {"type": "string", "minLength": 1, "maxLength": 20},
            "flag": {"type": "boolean"},
            "vals": {"type": "array", "items": {"type": "number"}, "maxItems": 5},
        },
        "required": ["id", "name"],
        "additionalProperties": False,
    }
    validator = jsonschema.Draft202012Validator(schema)
    docs = []
    for _ in range(1000):
        if rng.random() < 0.5:
            docs.append({
                "id": rng.randint(0, 500),
                "name": "a" * rng.randint(1, 20),
                "flag": rng.choice([True, False]),
                "vals": [rng.uniform(-10, 10) for _ in range(rng.randint(0, 5))],
            })
        else:
            docs.append(
                rng.choice([
                    {"id": -1, "name": "ok"},
                    {"id": True, "name": "ok"},
                    {"id": 10, "name": ""},
                    {"id": 10, "name": "ok", "extra": 1},
                    {"id": 10, "name": "ok", "vals": [1, 2, 3, 4, 5, 6]},
                    {"id": 10, "name": "ok", "vals": ["not_num"]},
                    {"id": 10, "name": "ok", "flag": 1},
                    {"name": "missing_id"},
                    "not_a_dict",
                    None,
                ])
            )

    stock_valid = [validator.is_valid(d) for d in docs]
    with zigaccel.install(enable_tier1=False, enable_tier2=True, enable_tier3=False):
        accel_valid = [validator.is_valid(d) for d in docs]
    assert accel_valid == stock_valid
