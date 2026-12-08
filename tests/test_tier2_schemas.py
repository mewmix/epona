"""Tests for Tier 2 generalized runtime schema specialization, binary layouts, LazyRecord, and jsonschema."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Annotated, Optional, TypedDict, Union

import jsonschema
import pytest
from pydantic import BaseModel, Field, PrivateAttr, field_validator

import zigaccel
from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from zigaccel.tier2.binary_schema import BinaryField, BinaryLayout
from zigaccel.tier2.descriptors import CompiledSchema, compile_schema, is_pydantic_fast_construct_safe

pytestmark = pytest.mark.skipif(not CORE_AVAILABLE, reason="_zigaccel_core required")


@dataclass
class PointDC:
    x: float
    y: float
    label: str = "origin"


class ProfileTD(TypedDict):
    uid: int
    name: str
    score: float
    tags: list[str]
    note: Optional[str]


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=32)
    qty: int = Field(ge=1, le=1000)
    price: float = Field(ge=0.0)


class OrderModel(BaseModel):
    order_id: int = Field(ge=0)
    customer: str = Field(min_length=1)
    items: list[OrderItem]
    priority: Union[int, str] = "normal"


class UnsafeModel(BaseModel):
    _secret: int = PrivateAttr(default=0)
    x: int

    @field_validator("x")
    @classmethod
    def check_even(cls, v: int) -> int:
        if v % 2 != 0:
            raise ValueError("must be even")
        return v


def test_recursive_schema_primitives_unions_and_dataclasses():
    sc_dc = compile_schema(PointDC)
    assert sc_dc is not None
    p = sc_dc.try_validate({"x": 3, "y": 4.5})
    assert isinstance(p, PointDC) and p == PointDC(3.0, 4.5, "origin")
    assert type(p.x) is float
    # Reject bool where int expected, reject extra field for dataclass
    assert sc_dc.try_validate({"x": True, "y": 1.0}) is GUARD_FALLBACK
    assert sc_dc.try_validate({"x": 1.0, "y": 2.0, "extra": 9}) is GUARD_FALLBACK

    sc_td = compile_schema(ProfileTD)
    assert sc_td is not None
    valid = {"uid": 10**40, "name": "alice", "score": 99.5, "tags": ["a", "b"], "note": None}
    assert sc_td.try_validate(valid) == valid  # arbitrary precision int supported!
    assert sc_td.try_validate({"uid": True, "name": "a", "score": 1.0, "tags": [], "note": None}) is GUARD_FALLBACK

    # Tuple & dict & Union schemas
    sc_tup = compile_schema(tuple[int, str, Optional[float]])
    assert sc_tup.try_validate((42, "ok", None)) == (42, "ok", None)
    assert sc_tup.try_validate((42, "ok", 1)) == (42, "ok", 1.0)
    assert sc_tup.try_validate((42, "ok")) is GUARD_FALLBACK

    sc_dict = compile_schema(dict[str, Union[int, float]])
    assert sc_dict.try_validate({"a": 1, "b": 2.5}) == {"a": 1, "b": 2.5}
    assert sc_dict.try_validate({"a": "bad"}) is GUARD_FALLBACK


def test_nested_pydantic_schema_and_fingerprint_guard():
    assert is_pydantic_fast_construct_safe(OrderModel)
    assert not is_pydantic_fast_construct_safe(UnsafeModel)
    assert compile_schema(UnsafeModel) is None

    sc = compile_schema(OrderModel)
    assert sc is not None
    raw = {
        "order_id": 7,
        "customer": "bob",
        "items": [{"sku": "A1", "qty": 2, "price": 10.5}, {"sku": "B2", "qty": 1, "price": 5}],
    }
    expected = OrderModel.model_validate(raw)
    got = sc.try_validate(raw)
    assert got == expected
    assert got.model_fields_set == expected.model_fields_set
    assert isinstance(got.items[0], OrderItem)
    # Bounds violation returns GUARD_FALLBACK
    bad = dict(raw, order_id=-1)
    assert sc.try_validate(bad) is GUARD_FALLBACK


def test_verified_str_provenance():
    s = "hello_ascii_123"
    vs = core.validate_ascii_str(s, True)
    assert isinstance(vs, core.VerifiedStr)
    assert isinstance(vs, str)
    assert vs == s
    # Second validation hits O(1) Py_IS_TYPE provenance fast path returning same object
    vs2 = core.validate_ascii_str(vs, True)
    assert vs2 is vs
    # Non-ASCII falls back cleanly
    assert core.validate_ascii_str("café", True) is GUARD_FALLBACK


def test_fused_schema_filter_sum():
    recs = [{"id": i, "amount": i * 1.5} for i in range(1000)]
    expected = sum(r["amount"] for r in recs if r["id"] > 500)
    got = CompiledSchema.filter_sum(recs, "id", ">", 500.0, "amount")
    assert got == expected


def test_binary_layout_lazy_record_and_fused_aggregation():
    layout = BinaryLayout([
        BinaryField("magic", "u16_be"),
        BinaryField("flags", "bool"),
        BinaryField("seq", "varint_u64"),
        BinaryField("price", "f64_le"),
        BinaryField("tag", "len_u16_str"),
        BinaryField("big", "u256_be"),
    ])

    def encode_varint(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            if n:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    big_val = (1 << 200) + 123456789
    pkt = (
        struct.pack(">HB", 0xCAFE, 1)
        + encode_varint(300)
        + struct.pack("<d", 42.25)
        + struct.pack(">H", 3)
        + b"ETH"
        + big_val.to_bytes(32, "big")
    )

    d = layout.decode_dict(memoryview(pkt))
    assert d == {"magic": 0xCAFE, "flags": True, "seq": 300, "price": 42.25, "tag": "ETH", "big": big_val}

    # LazyRecord deferred materialization
    lazy = layout.decode_lazy(pkt)
    assert len(lazy) == 6
    assert lazy["price"] == 42.25
    assert lazy["big"] == big_val
    assert lazy.materialize() == d

    # Fused zero-object batch sum over binary frames
    frames = [
        struct.pack(">HB", 0xCAFE, 1)
        + encode_varint(i)
        + struct.pack("<d", float(i) * 0.5)
        + struct.pack(">H", 2)
        + b"OK"
        + (i).to_bytes(32, "big")
        for i in range(200)
    ]
    assert layout.batch_sum_field(frames, "price") == sum(i * 0.5 for i in range(200))
    assert layout.batch_sum_field(frames, "seq") == sum(range(200))


def test_transparent_jsonschema_acceleration_and_error_parity():
    schema = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "minimum": 0, "maximum": 10000},
            "name": {"type": "string", "minLength": 1, "maxLength": 64},
            "score": {"type": "number", "minimum": 0.0},
            "active": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
        },
        "required": ["id", "name", "active"],
        "additionalProperties": False,
    }
    validator = jsonschema.Draft202012Validator(schema)
    valid_doc = {"id": 42, "name": "alice", "score": 9.5, "active": True, "tags": ["x", "y"]}

    with zigaccel.install(enable_tier1=False, enable_tier2=True, enable_tier3=False):
        assert validator.is_valid(valid_doc) is True
        validator.validate(valid_doc)

        for bad in [
            {"id": -1, "name": "a", "active": True},
            {"id": True, "name": "a", "active": True},
            {"id": 1, "name": "", "active": True},
            {"id": 1, "name": "a", "active": True, "extra": 1},
            {"id": 1, "name": "a", "active": True, "tags": [123]},
        ]:
            assert validator.is_valid(bad) is False
            with pytest.raises(jsonschema.ValidationError):
                validator.validate(bad)

        st = zigaccel.stats()["tier2"]
        assert st["hits"] >= 2
        assert st["fallbacks"] >= 10


def test_jsonschema_mutation_and_intersecting_bounds():
    rule = {"type": "integer", "minimum": 10, "exclusiveMinimum": 2,
            "maximum": 20, "exclusiveMaximum": 25}
    validator = jsonschema.Draft202012Validator({"type": "array", "items": rule})
    with zigaccel.install(enable_tier3=False) as rt:
        assert validator.is_valid([12])
        assert rt.stats()["tier2"]["hits"] == 1
        assert not validator.is_valid([9])
        assert not validator.is_valid([21])
        rule["minimum"] = 15
        assert not validator.is_valid([12])
        assert validator.is_valid([18])
