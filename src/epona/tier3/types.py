"""Compact static type lattice and runtime argument type observation for Tier 3."""

from __future__ import annotations

from enum import Enum


class TypeKind(Enum):
    I64 = "i64"
    F64 = "f64"
    BOOL = "bool"
    BYTES = "bytes"
    BYTEARRAY = "bytearray"
    STR = "str"
    LIST_I64 = "list[i64]"
    LIST_F64 = "list[f64]"
    TUPLE_I64 = "tuple[i64]"
    TUPLE_F64 = "tuple[f64]"
    DICT = "dict"
    LIST_DICT = "list[dict]"
    TUPLE_DICT = "tuple[dict]"
    TUPLE2_I64_LIST_I64 = "tuple[i64,list[i64]]"
    TUPLE2_I64_LIST_F64 = "tuple[i64,list[f64]]"
    TUPLE2_I64_TUPLE_F64 = "tuple[i64,tuple[f64]]"
    RANGE = "range"
    NONE = "none"
    UNKNOWN = "unknown"

    @property
    def is_numeric(self) -> bool:
        return self in (TypeKind.I64, TypeKind.F64)

    @property
    def is_sequence(self) -> bool:
        return self in (
            TypeKind.BYTES,
            TypeKind.BYTEARRAY,
            TypeKind.STR,
            TypeKind.LIST_I64,
            TypeKind.LIST_F64,
            TypeKind.TUPLE_I64,
            TypeKind.TUPLE_F64,
            TypeKind.LIST_DICT,
            TypeKind.TUPLE_DICT,
        )

    @property
    def tup2_seq_type(self) -> TypeKind | None:
        return {
            TypeKind.TUPLE2_I64_LIST_I64: TypeKind.LIST_I64,
            TypeKind.TUPLE2_I64_LIST_F64: TypeKind.LIST_F64,
            TypeKind.TUPLE2_I64_TUPLE_F64: TypeKind.TUPLE_F64,
        }.get(self)

    @property
    def element_type(self) -> TypeKind | None:
        return {
            TypeKind.LIST_I64: TypeKind.I64,
            TypeKind.LIST_F64: TypeKind.F64,
            TypeKind.TUPLE_I64: TypeKind.I64,
            TypeKind.TUPLE_F64: TypeKind.F64,
            TypeKind.LIST_DICT: TypeKind.DICT,
            TypeKind.TUPLE_DICT: TypeKind.DICT,
            TypeKind.BYTES: TypeKind.I64,
            TypeKind.BYTEARRAY: TypeKind.I64,
            TypeKind.STR: TypeKind.I64,
            TypeKind.RANGE: TypeKind.I64,
        }.get(self)

    @property
    def py_guard_type(self) -> type | None:
        return {
            TypeKind.I64: int,
            TypeKind.F64: float,
            TypeKind.BOOL: bool,
            TypeKind.BYTES: bytes,
            TypeKind.BYTEARRAY: bytearray,
            TypeKind.STR: str,
            TypeKind.LIST_I64: list,
            TypeKind.LIST_F64: list,
            TypeKind.TUPLE_I64: tuple,
            TypeKind.TUPLE_F64: tuple,
            TypeKind.DICT: dict,
            TypeKind.LIST_DICT: list,
            TypeKind.TUPLE_DICT: tuple,
            TypeKind.TUPLE2_I64_LIST_I64: tuple,
            TypeKind.TUPLE2_I64_LIST_F64: tuple,
            TypeKind.TUPLE2_I64_TUPLE_F64: tuple,
            TypeKind.RANGE: range,
            TypeKind.NONE: type(None),
        }.get(self)


    @property
    def elem_guard_code(self) -> int:
        """O(1) container element representation tag for C PIC dispatch."""
        if self in (TypeKind.LIST_I64, TypeKind.TUPLE_I64):
            return 1
        if self in (TypeKind.LIST_F64, TypeKind.TUPLE_F64):
            return 2
        if self == TypeKind.TUPLE2_I64_LIST_I64:
            return 4
        if self == TypeKind.TUPLE2_I64_LIST_F64:
            return 5
        if self == TypeKind.TUPLE2_I64_TUPLE_F64:
            return 6
        if self in (TypeKind.LIST_DICT, TypeKind.TUPLE_DICT):
            return 7
        return 0


class ValueType:
    __slots__ = ("kind",)

    def __init__(self, kind: TypeKind) -> None:
        self.kind = kind

    def __eq__(self, other: object) -> bool:
        return type(other) is ValueType and self.kind == other.kind

    def __hash__(self) -> int:
        return hash(self.kind)

    def __str__(self) -> str:
        return self.kind.value

    def __repr__(self) -> str:
        return f"ValueType(kind={self.kind!r})"


_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


def observe_value_type(val: Any, *, max_sample: int = 16) -> TypeKind:
    """Infer concrete ValueType from a live Python object with strict exact-type checks (zero slice allocs)."""
    tp = type(val)
    if tp is bool:
        return TypeKind.BOOL
    if tp is int:
        if _I64_MIN <= val <= _I64_MAX:
            return TypeKind.I64
        return TypeKind.UNKNOWN
    if tp is float:
        return TypeKind.F64
    if tp is bytes:
        return TypeKind.BYTES
    if tp is bytearray:
        return TypeKind.BYTEARRAY
    if tp is str:
        if val.isascii():
            return TypeKind.STR
        return TypeKind.UNKNOWN
    if tp is range:
        return TypeKind.RANGE
    if tp is dict:
        return TypeKind.DICT
    if val is None:
        return TypeKind.NONE
    if tp is list or tp is tuple:
        n = len(val)
        if n == 0:
            return TypeKind.UNKNOWN
        x0 = val[0]
        t0 = type(x0)
        if t0 is dict:
            return TypeKind.LIST_DICT if tp is list else TypeKind.TUPLE_DICT
        if tp is tuple and n == 2 and t0 is int and _I64_MIN <= x0 <= _I64_MAX:
            x1 = val[1]
            t1 = type(x1)
            if t1 is list or t1 is tuple:
                sub_ty = observe_value_type(x1, max_sample=max_sample)
                if sub_ty == TypeKind.LIST_F64:
                    return TypeKind.TUPLE2_I64_LIST_F64
                if sub_ty == TypeKind.LIST_I64:
                    return TypeKind.TUPLE2_I64_LIST_I64
                if sub_ty == TypeKind.TUPLE_F64:
                    return TypeKind.TUPLE2_I64_TUPLE_F64
                return TypeKind.UNKNOWN
        limit = n if n < max_sample else max_sample
        if t0 is int:
            if not (_I64_MIN <= x0 <= _I64_MAX):
                return TypeKind.UNKNOWN
            for i in range(1, limit):
                xi = val[i]
                if type(xi) is not int or not (_I64_MIN <= xi <= _I64_MAX):
                    return TypeKind.UNKNOWN
            return TypeKind.LIST_I64 if tp is list else TypeKind.TUPLE_I64
        if t0 is float:
            for i in range(1, limit):
                if type(val[i]) is not float:
                    return TypeKind.UNKNOWN
            return TypeKind.LIST_F64 if tp is list else TypeKind.TUPLE_F64
        return TypeKind.UNKNOWN
    return TypeKind.UNKNOWN


def promote_numeric(a: TypeKind, b: TypeKind) -> TypeKind | None:
    """Numeric type promotion matching Python arithmetic semantics."""
    if a == TypeKind.I64 and b == TypeKind.I64:
        return TypeKind.I64
    if a in (TypeKind.I64, TypeKind.F64) and b in (TypeKind.I64, TypeKind.F64):
        return TypeKind.F64
    return None
