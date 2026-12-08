"""Tier 2: Generalized runtime schema specialization, binary layouts, and Pydantic acceleration."""

from zigaccel.tier2.binary_schema import BinaryLayout, BinaryField
from zigaccel.tier2.descriptors import CompiledSchema, compile_schema
from zigaccel.tier2.pydantic_hook import PydanticAccelerator

__all__ = [
    "CompiledSchema",
    "compile_schema",
    "BinaryLayout",
    "BinaryField",
    "PydanticAccelerator",
]
