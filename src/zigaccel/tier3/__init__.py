"""Tier 3: Automatic profile-guided hot-path bytecode -> Typed IR -> Zig compilation pipeline."""

from zigaccel.tier3.types import TypeKind, ValueType, observe_value_type

__all__ = ["TypeKind", "ValueType", "observe_value_type"]
