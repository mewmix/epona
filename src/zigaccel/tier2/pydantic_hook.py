"""Transparent, schema-fingerprint-guarded Pydantic v2 acceleration hook."""

from __future__ import annotations

import typing
from typing import Any, get_args, get_origin

from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK
from zigaccel.telemetry import Telemetry
from zigaccel.tier2.descriptors import CompiledSchema, compile_schema


def _has_nested_pydantic(cls: type) -> bool:
    for finfo in cls.model_fields.values():
        ann = finfo.annotation
        if isinstance(ann, type) and hasattr(ann, "model_fields"):
            return True
        if get_origin(ann) is list and get_args(ann):
            inner = get_args(ann)[0]
            if isinstance(inner, type) and hasattr(inner, "model_fields"):
                return True
    return False


class PydanticAccelerator:
    """Transparently accelerates unmodified Pydantic v2 BaseModel.model_validate calls.

    For eligible flat models, binds a C-level slot constructor directly inside `_zigaccel_core.Schema`
    so validation + Pydantic object construction execute in a single Zig+C crossing with minimal
    Python wrapper overhead. Falls back transparently to stock `pydantic_core` on any custom
    validator, nested coercion edge case, extra kwargs, or invalid input.
    """

    def __init__(self, telemetry: Telemetry | None = None) -> None:
        self._telemetry = telemetry or Telemetry()
        self._fast_cache: dict[type, Any] = {}
        self._compiled_cache: dict[type, CompiledSchema | None] = {}
        self._orig_model_validate: Any = None
        self._installed = False

    def _compile_for_class(self, cls: type) -> Any:
        compiled = compile_schema(cls, telemetry=self._telemetry, construct_objects=True)
        self._compiled_cache[cls] = compiled
        if compiled is None:
            self._fast_cache[cls] = None
            return None
        if not _has_nested_pydantic(cls):
            all_fields = frozenset(cls.model_fields.keys())
            req_fields = frozenset(k for k, f in cls.model_fields.items() if f.is_required())
            has_defaults = len(req_fields) < len(all_fields)
            compiled._native.bind_pydantic(cls, all_fields, has_defaults)
            fast_fn = compiled._native.try_validate_pydantic
            self._fast_cache[cls] = fast_fn
            return fast_fn
        self._fast_cache[cls] = compiled.try_validate
        return compiled.try_validate

    def install(self) -> bool:
        if self._installed or not CORE_AVAILABLE:
            return False
        try:
            from pydantic import BaseModel
        except ImportError:
            return False

        orig_cm = BaseModel.__dict__["model_validate"]
        orig_func = orig_cm.__func__
        self._orig_model_validate = orig_cm
        fast_cache = self._fast_cache
        compile_for_class = self._compile_for_class
        hits = self._telemetry.tier2_hits
        fallbacks = self._telemetry.tier2_fallbacks
        sentinel = GUARD_FALLBACK

        @classmethod
        def _guarded_model_validate(cls: type, obj: Any, **kwargs: Any) -> Any:
            if not kwargs and type(obj) is dict:
                fn = fast_cache.get(cls, sentinel)
                if fn is sentinel:
                    fn = compile_for_class(cls)
                if fn is not None:
                    res = fn(obj)
                    if res is not sentinel:
                        return res
            fallbacks[cls.__name__] += 1
            return orig_func(cls, obj, **kwargs)

        BaseModel.model_validate = _guarded_model_validate  # type: ignore[assignment]
        self._installed = True
        return True

    def sync_telemetry(self) -> None:
        for cls, compiled in self._compiled_cache.items():
            if compiled is not None:
                h, _ = compiled._native.stats()
                if h:
                    self._telemetry.tier2_hits[cls.__name__] = h

    def uninstall(self) -> None:
        if not self._installed:
            return
        try:
            from pydantic import BaseModel
            if self._orig_model_validate is not None:
                BaseModel.model_validate = self._orig_model_validate  # type: ignore[assignment]
        except ImportError:
            pass
        self._orig_model_validate = None
        self._fast_cache.clear()
        self._compiled_cache.clear()
        self._installed = False
