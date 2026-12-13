"""Tier 2 schema, layout and validation APIs. Load only the requested backend."""
from importlib import import_module

_EXPORTS = {
    "CompiledSchema": "descriptors",
    "compile_schema": "descriptors",
    "BinaryLayout": "binary_schema",
    "BinaryField": "binary_schema",
    "PydanticAccelerator": "pydantic_hook",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    globals()[name] = value
    return value
