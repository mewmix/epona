"""Tier 3: Automatic profile-guided hot-path bytecode -> Typed IR -> Zig compilation pipeline."""

from __future__ import annotations

__all__ = ["TypeKind", "ValueType", "observe_value_type"]


def __getattr__(name: str):
    if name in __all__:
        from zigaccel.tier3 import types as _types

        val = getattr(_types, name)
        globals()[name] = val
        return val
    raise AttributeError(name)
