import json
import random
import struct
from decimal import Decimal
from typing import TypedDict

import pytest

import epona


pytestmark = pytest.mark.skipif(not epona.CORE_AVAILABLE, reason="requires native core")


class Reading(TypedDict):
    value: float


def test_decimal_json_differential_and_restores_encoder():
    rng = random.Random(491)
    values = [struct.unpack("d", rng.randbytes(8))[0] for _ in range(1200)]
    values = [x for x in values if x == x and abs(x) != float("inf")] + [0.0, -0.0, 1e-4, 1e16, 10**70]
    document = {"readings": [{"value": x} for x in values]}
    expected = json.dumps(document)
    compact = json.dumps(document, separators=(",", ":"))
    decoder = json._default_decoder.scan_once
    encoder = json.encoder.c_make_encoder
    before = epona.core.decimal_counts()
    with epona.install(enable_decimal_json=True, enable_tier1=False, enable_tier3=False):
        assert json.dumps(document) == expected
        assert json.dumps(document, separators=(",", ":")) == compact
        for x, row in zip(values, json.loads(expected)["readings"]):
            if type(x) is float:
                assert struct.pack("d", x) == struct.pack("d", row["value"])
            else:
                assert type(row["value"]) is int and row["value"] == x
        assert json.loads('{"v":1.25}', parse_float=Decimal) == {"v": Decimal("1.25")}
        assert epona.compile_schema(Reading).try_validate_json('{"value":1.25}') == {"value": 1.25}
        cycle = [1.2]
        cycle.append(cycle)
        with pytest.raises(ValueError, match="Circular reference"):
            json.dumps(cycle)
        with pytest.raises(ValueError, match="Out of range"):
            json.dumps([float("inf")], allow_nan=False)
        assert json.dumps(["\ud800", -0.0]) == '["\\ud800", -0.0]'
        assert json.dumps({"b": 1.5, "a": 2.0}, sort_keys=True) == '{"a": 2.0, "b": 1.5}'
    assert all(end > start for start, end in zip(before, epona.core.decimal_counts()))
    assert json._default_decoder.scan_once is decoder
    assert json.encoder.c_make_encoder is encoder


def test_decimal_primitives_decline_other_syntax():
    for token in ("+1", " 1", "01", "1_0", "1.", ".2", "NaN", "1e309", "١.٢"):
        assert epona.core.try_parse_decimal(token) is epona.GUARD_FALLBACK
    assert struct.pack("d", epona.core.try_parse_decimal("-0")) == struct.pack("d", -0.0)
    assert epona.core.try_format_decimal(5e-324) == repr(5e-324)
    assert epona.core.try_format_decimal(float("inf")) is epona.GUARD_FALLBACK
