"""Tier 2: Generalized binary protocol layout descriptor, LazyRecord, and fused stream aggregation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core

# Must match BinKind enum in native/schema_engine.zig
BIN_KINDS: dict[str, int] = {
    "u8": 0,
    "u16_be": 1,
    "u16_le": 2,
    "u32_be": 3,
    "u32_le": 4,
    "u64_be": 5,
    "u64_le": 6,
    "i8": 7,
    "i16_be": 8,
    "i16_le": 9,
    "i32_be": 10,
    "i32_le": 11,
    "i64_be": 12,
    "i64_le": 13,
    "f32_be": 14,
    "f32_le": 15,
    "f64_be": 16,
    "f64_le": 17,
    "bool": 18,
    "fixed_bytes": 19,
    "len_u16_bytes": 20,
    "len_u16_str": 21,
    "len_u32_bytes": 22,
    "u256_be": 23,
    "varint_u64": 24,
}


@dataclass(frozen=True)
class BinaryField:
    name: str
    kind: str
    param: int = 0


class BinaryLayout:
    """Compiled binary protocol descriptor with eager dict/tuple, LazyRecord, and fused aggregation."""

    def __init__(self, fields: Sequence[BinaryField], *, exact_len: bool = True) -> None:
        if not CORE_AVAILABLE:
            raise RuntimeError("_zigaccel_core native extension not available")
        self.fields = tuple(fields)
        self.exact_len = exact_len
        self._name_to_idx = {f.name: i for i, f in enumerate(self.fields)}
        specs: list[tuple[int, int]] = []
        names: list[str] = []
        for f in self.fields:
            if f.kind not in BIN_KINDS:
                raise ValueError(f"Unsupported binary field kind: {f.kind!r}")
            specs.append((BIN_KINDS[f.kind], f.param))
            names.append(f.name)
        self._schema = core.compile_binary_schema(specs, names, exact_len)

    def decode_dict(self, buf: Any) -> dict[str, Any]:
        res = self._schema.try_decode_dict(buf)
        if res is GUARD_FALLBACK:
            raise ValueError("binary frame failed schema validation")
        return res

    def try_decode_dict(self, buf: Any) -> dict[str, Any] | None:
        res = self._schema.try_decode_dict(buf)
        return None if res is GUARD_FALLBACK else res

    def decode_tuple(self, buf: Any) -> tuple[Any, ...]:
        res = self._schema.try_decode_tuple(buf)
        if res is GUARD_FALLBACK:
            raise ValueError("binary frame failed schema validation")
        return res

    def decode_lazy(self, buf: Any) -> Any:
        """Validate frame in Zig and return LazyRecord (zero field objects materialized until accessed)."""
        res = self._schema.try_decode_lazy(buf)
        if res is GUARD_FALLBACK:
            raise ValueError("binary frame failed schema validation")
        return res

    def batch_sum_field(self, frames: list[Any], field_name: str) -> int | float:
        """Fused zero-object binary stream sum of one numeric field across a batch of packets."""
        idx = self._name_to_idx[field_name]
        res = self._schema.try_batch_sum_field(frames, idx)
        if res is GUARD_FALLBACK:
            # Transparent Python fallback
            return sum(self.decode_dict(b)[field_name] for b in frames)
        return res
