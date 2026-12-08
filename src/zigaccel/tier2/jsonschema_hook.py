"""Tier 2: Transparent generalized JSON Schema specialization via `_zigaccel_core.Schema`.

Compiles JSON Schema (Draft 7 / 2019-09 / 2020-12) dicts into the exact same flat
`SchemaNode[]` native Zig arena used for dataclasses and Pydantic models, executing
zero-copy `try_check()` in Zig with 100% transparent fallback to stock `jsonschema`
on any unsupported keyword or invalid input (preserving exact ValidationError messages).
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from zigaccel.telemetry import Telemetry
from zigaccel.tier2.descriptors import (
    EXTRA_ALLOW,
    EXTRA_FORBID,
    FLOAT_FLAG_FINITE,
    FLOAT_FLAG_HAS_MAX,
    FLOAT_FLAG_HAS_MIN,
    INT_FLAG_HAS_MAX,
    INT_FLAG_HAS_MIN,
    NODE_ANY,
    NODE_BOOL,
    NODE_FLOAT,
    NODE_INT,
    NODE_LIST,
    NODE_NONE,
    NODE_STR,
    NODE_STRUCT,
    NODE_UNION,
    _ArenaBuilder,
)

_SUPPORTED_JSONSCHEMA_KEYS = frozenset({
    "$schema",
    "$id",
    "title",
    "description",
    "default",
    "examples",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "items",
    "minItems",
    "maxItems",
})


def _compile_json_node(builder: _ArenaBuilder, schema: Any) -> int | None:
    if schema is True:
        return builder.add_node(NODE_ANY)
    if not isinstance(schema, dict):
        return None
    # Strictly reject any unsupported JSON Schema keyword (e.g. $ref, pattern, allOf, format, uniqueItems)
    if not set(schema.keys()).issubset(_SUPPORTED_JSONSCHEMA_KEYS):
        return None

    js_type = schema.get("type")
    if js_type is None:
        if "properties" in schema or "required" in schema:
            js_type = "object"
        else:
            return None

    if isinstance(js_type, list):
        cids: list[int] = []
        for sub_t in js_type:
            sub_schema = dict(schema)
            sub_schema["type"] = sub_t
            cid = _compile_json_node(builder, sub_schema)
            if cid is None:
                return None
            cids.append(cid)
        cstart = len(builder.children)
        builder.children.extend(cids)
        return builder.add_node(NODE_UNION, child_start=cstart, child_count=len(cids))

    if js_type == "null":
        return builder.add_node(NODE_NONE)
    if js_type == "boolean":
        return builder.add_node(NODE_BOOL)
    if js_type == "integer":
        flags = 0
        min_i = 0
        max_i = -1
        if "minimum" in schema:
            if not isinstance(schema["minimum"], int) or isinstance(schema["minimum"], bool):
                return None
            flags |= INT_FLAG_HAS_MIN
            min_i = schema["minimum"]
        if "exclusiveMinimum" in schema:
            if not isinstance(schema["exclusiveMinimum"], int) or isinstance(schema["exclusiveMinimum"], bool):
                return None
            flags |= INT_FLAG_HAS_MIN
            bound = schema["exclusiveMinimum"] + 1
            min_i = max(min_i, bound) if "minimum" in schema else bound
        if "maximum" in schema:
            if not isinstance(schema["maximum"], int) or isinstance(schema["maximum"], bool):
                return None
            flags |= INT_FLAG_HAS_MAX
            max_i = schema["maximum"]
        if "exclusiveMaximum" in schema:
            if not isinstance(schema["exclusiveMaximum"], int) or isinstance(schema["exclusiveMaximum"], bool):
                return None
            flags |= INT_FLAG_HAS_MAX
            bound = schema["exclusiveMaximum"] - 1
            max_i = min(max_i, bound) if "maximum" in schema else bound
        if not (-(1 << 63) <= min_i < 1 << 63 and -(1 << 63) <= max_i < 1 << 63):
            return None
        return builder.add_node(NODE_INT, flags=flags, min_i=min_i, max_i=max_i)
    if js_type == "number":
        flags = FLOAT_FLAG_FINITE
        min_f = 0.0
        max_f = 0.0
        if "exclusiveMinimum" in schema or "exclusiveMaximum" in schema:
            return None
        for key, flag in (("minimum", FLOAT_FLAG_HAS_MIN), ("maximum", FLOAT_FLAG_HAS_MAX)):
            if key in schema:
                value = schema[key]
                if type(value) not in (int, float) or abs(value) > 2**53:
                    return None
                flags |= flag
                if key == "minimum":
                    min_f = float(value)
                else:
                    max_f = float(value)
        return builder.add_node(NODE_FLOAT, flags=flags, min_f=min_f, max_f=max_f)
    if js_type == "string":
        min_len = int(schema.get("minLength", 0))
        max_len = int(schema["maxLength"]) if "maxLength" in schema else -1
        return builder.add_node(NODE_STR, min_i=min_len, max_i=max_len)
    if js_type == "array":
        items_schema = schema.get("items", True)
        child = _compile_json_node(builder, items_schema)
        if child is None:
            return None
        min_len = int(schema.get("minItems", 0))
        max_len = int(schema["maxItems"]) if "maxItems" in schema else -1
        return builder.add_node(NODE_LIST, min_i=min_len, max_i=max_len, child_start=child)
    if js_type == "object":
        addl = schema.get("additionalProperties", True)
        if addl is True:
            extra_flag = EXTRA_ALLOW
        elif addl is False:
            extra_flag = EXTRA_FORBID
        else:
            return None  # typed additionalProperties dict schema -> fallback
        props = schema.get("properties", {})
        if not isinstance(props, dict):
            return None
        req_set = set(schema.get("required", ()))
        if not req_set.issubset(props.keys()):
            # Required keys not in properties -> fallback
            return None
        field_entries: list[tuple[str, int, bool, Any, bool]] = []
        for fname, fschema in props.items():
            fnode = _compile_json_node(builder, fschema)
            if fnode is None:
                return None
            field_entries.append((fname, fnode, fname in req_set, None, False))
        fstart = len(builder.fields)
        builder.fields.extend(field_entries)
        return builder.add_node(NODE_STRUCT, flags=extra_flag, child_start=fstart, child_count=len(field_entries))

    return None


def compile_json_schema(schema: dict[str, Any]) -> Any | None:
    """Compile a JSON Schema dict into a native `_zigaccel_core.Schema` or return None."""
    if not CORE_AVAILABLE:
        return None
    builder = _ArenaBuilder()
    root = _compile_json_node(builder, schema)
    if root is None:
        return None
    return core.compile_schema(builder.nodes, builder.children, builder.fields, root)


class JsonSchemaAccelerator:
    """Transparently accelerates unmodified `jsonschema` validators via Tier 2 Zig Schemas."""

    def __init__(self, telemetry: Telemetry | None = None) -> None:
        self._telemetry = telemetry or Telemetry()
        self._orig_methods: list[tuple[type, str, Any]] = []
        self._compiled_by_validator: dict[int, tuple[Any, Any, Any]] = {}
        self._installed = False

    def _get_checker(self, validator: Any) -> Any:
        vid = id(validator)
        cached = self._compiled_by_validator.get(vid)
        schema_obj = getattr(validator, "schema", None)
        if cached is not None and cached[0] is validator:
            return cached[2] if cached[2] is not None and cached[1] == schema_obj else None
        # jsonschema stores the original keyword handlers and values at construction.
        # A top-level replacement before first use can already disagree with schema.
        entries = getattr(validator, "_validators", None)
        if entries is None or not isinstance(schema_obj, dict):
            return None
        active = {key: value for _, key, value in entries}
        if any(schema_obj.get(key) is not value for key, value in active.items()):
            return None
        if any(key in validator.VALIDATORS and key not in active for key in schema_obj):
            return None
        compiled = compile_json_schema(schema_obj) if isinstance(schema_obj, dict) else None
        checker = compiled.try_check if compiled is not None else None
        if compiled is not None:
            self._telemetry.tier2_schemas_compiled += 1
        # Bound cache size
        if len(self._compiled_by_validator) > 256:
            self._compiled_by_validator.clear()
        self._compiled_by_validator[vid] = (validator, deepcopy(schema_obj), checker) if checker else (validator, None, None)
        return checker

    def _activate_module(self, jsonschema: Any) -> bool:
        if self._orig_methods:
            return True
        validator_classes = [
            cls
            for cls in (
                getattr(jsonschema, "Draft202012Validator", None),
                getattr(jsonschema, "Draft201909Validator", None),
                getattr(jsonschema, "Draft7Validator", None),
            )
            if cls is not None
        ]
        if not validator_classes:
            return False

        accel = self
        sentinel = GUARD_FALLBACK
        hits = self._telemetry.tier2_hits
        fallbacks = self._telemetry.tier2_fallbacks

        for vcls in validator_classes:
            orig_validate = vcls.validate
            orig_is_valid = vcls.is_valid

            def _make_validate(orig: Any, label: str) -> Any:
                def _fast_validate(self_v: Any, *args: Any, **kwargs: Any) -> Any:
                    if len(args) == 1 and not kwargs:
                        checker = accel._get_checker(self_v)
                        if checker is not None and checker(args[0]) is not sentinel:
                            hits[label] += 1
                            return None
                    fallbacks[label] += 1
                    return orig(self_v, *args, **kwargs)
                return _fast_validate

            def _make_is_valid(orig: Any, label: str) -> Any:
                def _fast_is_valid(self_v: Any, instance: Any, _schema: Any = None) -> bool:
                    if _schema is None:
                        checker = accel._get_checker(self_v)
                        if checker is not None and checker(instance) is not sentinel:
                            hits[label] += 1
                            return True
                    fallbacks[label] += 1
                    return orig(self_v, instance, _schema)
                return _fast_is_valid

            self._orig_methods.append((vcls, "validate", orig_validate))
            self._orig_methods.append((vcls, "is_valid", orig_is_valid))
            vcls.validate = _make_validate(orig_validate, f"jsonschema.{vcls.__name__}")
            vcls.is_valid = _make_is_valid(orig_is_valid, f"jsonschema.{vcls.__name__}")
        return True

    def install(self) -> bool:
        import sys
        if self._installed or not CORE_AVAILABLE:
            return False
        mod = sys.modules.get("jsonschema")
        if mod is not None:
            self._activate_module(mod)
        self._installed = True
        return True

    def uninstall(self) -> None:
        if not self._installed:
            return
        for cls, attr, orig in self._orig_methods:
            try:
                setattr(cls, attr, orig)
            except Exception:
                pass
        self._orig_methods.clear()
        self._compiled_by_validator.clear()
        self._installed = False
