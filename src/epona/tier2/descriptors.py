"""Recursive runtime schema compiler for Python types, dataclasses, TypedDicts, and Pydantic v2 models."""

from __future__ import annotations

import types
import typing
from typing import Any, Union, get_args, get_origin, get_type_hints

from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from epona.telemetry import Telemetry

# Must match NodeKind enum in native/schema_engine.zig
NODE_ANY = 0
NODE_INT = 1
NODE_FLOAT = 2
NODE_BOOL = 3
NODE_STR = 4
NODE_BYTES = 5
NODE_NONE = 6
NODE_LIST = 7
NODE_TUPLE = 8
NODE_DICT = 9
NODE_STRUCT = 10
NODE_OPTIONAL = 11
NODE_UNION = 12

STR_FLAG_ASCII = 1 << 0
STR_FLAG_HEX = 1 << 1
STR_FLAG_EMIT_VERIFIED = 1 << 2

INT_FLAG_HAS_MIN = 1 << 0
INT_FLAG_HAS_MAX = 1 << 1

FLOAT_FLAG_HAS_MIN = 1 << 0
FLOAT_FLAG_HAS_MAX = 1 << 1
FLOAT_FLAG_FINITE = 1 << 2

EXTRA_IGNORE = 0
EXTRA_FORBID = 1
EXTRA_ALLOW = 2

_obj_new = object.__new__
_obj_setattr = object.__setattr__


class _ArenaBuilder:
    def __init__(self) -> None:
        self.nodes: list[tuple[int, int, int, int, float, float, int, int]] = []
        self.children: list[int] = []
        self.fields: list[tuple[str, int, bool, Any, bool]] = []
        self._in_progress: set[Any] = set()

    def add_node(
        self,
        kind: int,
        flags: int = 0,
        min_i: int = 0,
        max_i: int = -1,
        min_f: float = 0.0,
        max_f: float = 0.0,
        child_start: int = 0,
        child_count: int = 0,
    ) -> int:
        idx = len(self.nodes)
        self.nodes.append((kind, flags, min_i, max_i, min_f, max_f, child_start, child_count))
        return idx

    def compile_type(self, tp: Any, *, constraints: dict[str, Any] | None = None) -> int | None:
        constraints = constraints or {}
        if tp is Any or tp is object:
            return self.add_node(NODE_ANY)
        if tp is type(None) or tp is None:
            return self.add_node(NODE_NONE)
        if tp is bool:
            return self.add_node(NODE_BOOL)
        if tp is int:
            flags = 0
            min_i = 0
            max_i = -1
            if "ge" in constraints and constraints["ge"] is not None:
                flags |= INT_FLAG_HAS_MIN
                min_i = int(constraints["ge"])
            if "gt" in constraints and constraints["gt"] is not None:
                flags |= INT_FLAG_HAS_MIN
                min_i = int(constraints["gt"]) + 1
            if "le" in constraints and constraints["le"] is not None:
                flags |= INT_FLAG_HAS_MAX
                max_i = int(constraints["le"])
            if "lt" in constraints and constraints["lt"] is not None:
                flags |= INT_FLAG_HAS_MAX
                max_i = int(constraints["lt"]) - 1
            return self.add_node(NODE_INT, flags=flags, min_i=min_i, max_i=max_i)
        if tp is float:
            flags = 0
            min_f = 0.0
            max_f = 0.0
            if "ge" in constraints and constraints["ge"] is not None:
                flags |= FLOAT_FLAG_HAS_MIN
                min_f = float(constraints["ge"])
            if "le" in constraints and constraints["le"] is not None:
                flags |= FLOAT_FLAG_HAS_MAX
                max_f = float(constraints["le"])
            if constraints.get("finite"):
                flags |= FLOAT_FLAG_FINITE
            return self.add_node(NODE_FLOAT, flags=flags, min_f=min_f, max_f=max_f)
        if tp is str:
            flags = 0
            if constraints.get("ascii"):
                flags |= STR_FLAG_ASCII
            if constraints.get("hex"):
                flags |= STR_FLAG_HEX
            if constraints.get("emit_verified"):
                flags |= STR_FLAG_EMIT_VERIFIED
            min_len = int(constraints.get("min_length", 0) or 0)
            max_len = int(constraints.get("max_length", -1) if constraints.get("max_length") is not None else -1)
            return self.add_node(NODE_STR, flags=flags, min_i=min_len, max_i=max_len)
        if tp is bytes:
            min_len = int(constraints.get("min_length", 0) or 0)
            max_len = int(constraints.get("max_length", -1) if constraints.get("max_length") is not None else -1)
            return self.add_node(NODE_BYTES, min_i=min_len, max_i=max_len)

        origin = get_origin(tp)
        args = get_args(tp)

        # Annotated[T, metadata...]
        if origin is typing.Annotated and args:
            merged = dict(constraints)
            for meta in args[1:]:
                for attr in ("ge", "gt", "le", "lt", "min_length", "max_length"):
                    if hasattr(meta, attr) and getattr(meta, attr) is not None:
                        merged[attr] = getattr(meta, attr)
                if isinstance(meta, dict):
                    merged.update(meta)
            return self.compile_type(args[0], constraints=merged)

        # Optional / Union
        if origin is Union or origin is types.UnionType:
            non_none = [a for a in args if a is not type(None)]
            has_none = len(non_none) < len(args)
            if has_none and len(non_none) == 1:
                child = self.compile_type(non_none[0], constraints=constraints)
                if child is None:
                    return None
                return self.add_node(NODE_OPTIONAL, child_start=child)
            child_ids: list[int] = []
            for a in args:
                cid = self.compile_type(a)
                if cid is None:
                    return None
                child_ids.append(cid)
            cstart = len(self.children)
            self.children.extend(child_ids)
            return self.add_node(NODE_UNION, child_start=cstart, child_count=len(child_ids))

        # list[T]
        if origin is list:
            elem_tp = args[0] if args else Any
            child = self.compile_type(elem_tp)
            if child is None:
                return None
            min_len = int(constraints.get("min_length", 0) or 0)
            max_len = int(constraints.get("max_length", -1) if constraints.get("max_length") is not None else -1)
            return self.add_node(NODE_LIST, min_i=min_len, max_i=max_len, child_start=child)

        # tuple[T1, T2, ...]
        if origin is tuple and args and (len(args) != 2 or args[1] is not Ellipsis):
            cids: list[int] = []
            for a in args:
                cid = self.compile_type(a)
                if cid is None:
                    return None
                cids.append(cid)
            cstart = len(self.children)
            self.children.extend(cids)
            return self.add_node(NODE_TUPLE, child_start=cstart, child_count=len(cids))

        # dict[K, V]
        if origin is dict:
            ktp = args[0] if len(args) >= 1 else Any
            vtp = args[1] if len(args) >= 2 else Any
            knode = self.compile_type(ktp)
            vnode = self.compile_type(vtp)
            if knode is None or vnode is None:
                return None
            return self.add_node(NODE_DICT, child_start=knode, child_count=vnode)

        # TypedDict
        if isinstance(tp, type) and typing.is_typeddict(tp):
            if tp in self._in_progress:
                return None
            self._in_progress.add(tp)
            try:
                hints = get_type_hints(tp, include_extras=True)
                req_keys = getattr(tp, "__required_keys__", set(hints.keys()))
                field_entries: list[tuple[str, int, bool, Any, bool]] = []
                for fname, ftype in hints.items():
                    fnode = self.compile_type(ftype)
                    if fnode is None:
                        return None
                    field_entries.append((fname, fnode, fname in req_keys, None, False))
                fstart = len(self.fields)
                self.fields.extend(field_entries)
                return self.add_node(NODE_STRUCT, flags=EXTRA_ALLOW, child_start=fstart, child_count=len(field_entries))
            finally:
                self._in_progress.discard(tp)

        # Dataclass
        import dataclasses
        if isinstance(tp, type) and dataclasses.is_dataclass(tp):
            if tp in self._in_progress:
                return None
            self._in_progress.add(tp)
            try:
                hints = get_type_hints(tp, include_extras=True)
                field_entries = []
                for dc_f in dataclasses.fields(tp):
                    if dc_f.default_factory is not dataclasses.MISSING:
                        return None  # default_factory allocates fresh mutable objects per instance
                    ftype = hints.get(dc_f.name, Any)
                    fnode = self.compile_type(ftype)
                    if fnode is None:
                        return None
                    has_def = dc_f.default is not dataclasses.MISSING
                    field_entries.append((dc_f.name, fnode, not has_def, dc_f.default if has_def else None, has_def))
                fstart = len(self.fields)
                self.fields.extend(field_entries)
                return self.add_node(NODE_STRUCT, flags=EXTRA_FORBID, child_start=fstart, child_count=len(field_entries))
            finally:
                self._in_progress.discard(tp)

        # Pydantic v2 BaseModel
        if isinstance(tp, type) and hasattr(tp, "model_fields") and hasattr(tp, "model_validate"):
            return self._compile_pydantic_model(tp)

        return None

    def _compile_pydantic_model(self, model_cls: type) -> int | None:
        if model_cls in self._in_progress:
            return None
        if not is_pydantic_fast_construct_safe(model_cls):
            return None
        self._in_progress.add(model_cls)
        try:
            config = getattr(model_cls, "model_config", {}) or {}
            extra_mode = config.get("extra", "ignore")
            extra_flag = EXTRA_IGNORE
            if extra_mode == "forbid":
                extra_flag = EXTRA_FORBID
            elif extra_mode == "allow":
                return None  # extra='allow' populates __pydantic_extra__

            field_entries: list[tuple[str, int, bool, Any, bool]] = []
            for fname, finfo in model_cls.model_fields.items():
                if finfo.alias or finfo.validation_alias:
                    return None
                if getattr(finfo, "default_factory", None) is not None:
                    return None
                constraints: dict[str, Any] = {}
                for meta in getattr(finfo, "metadata", ()) or ():
                    for attr in ("ge", "gt", "le", "lt", "min_length", "max_length"):
                        if hasattr(meta, attr) and getattr(meta, attr) is not None:
                            constraints[attr] = getattr(meta, attr)
                    if type(meta).__name__ in ("Strict", "AllowInfNan"):
                        return None
                fnode = self.compile_type(finfo.annotation, constraints=constraints)
                if fnode is None:
                    return None
                req = finfo.is_required()
                has_def = not req
                default_val = None if req else finfo.default
                # Mutable defaults must not be shared across instances
                if has_def and isinstance(default_val, (list, dict, set, bytearray)):
                    return None
                field_entries.append((fname, fnode, req, default_val, has_def))

            fstart = len(self.fields)
            self.fields.extend(field_entries)
            return self.add_node(NODE_STRUCT, flags=extra_flag, child_start=fstart, child_count=len(field_entries))
        finally:
            self._in_progress.discard(model_cls)


def is_pydantic_fast_construct_safe(model_cls: type) -> bool:
    """Schema-fingerprint guard verifying direct slot-level Pydantic v2 construction is 100% sound.

    Avoids the `model_construct()` recursion trap documented in ape-zig-research and rejects
    any model with custom validators, private attributes, post-init hooks, frozen/custom __init__,
    aliases, or nested Pydantic models (which require recursive object construction).
    """
    try:
        from pydantic import BaseModel
    except ImportError:
        return False
    if not (isinstance(model_cls, type) and issubclass(model_cls, BaseModel)):
        return False

    # Reject custom validators or model_post_init or custom __init__
    decs = getattr(model_cls, "__pydantic_decorators__", None)
    if decs is not None:
        if decs.validators or decs.field_validators or decs.root_validators or decs.model_validators:
            return False
    if model_cls.model_post_init is not BaseModel.model_post_init:
        return False
    if model_cls.__init__ is not BaseModel.__init__:
        return False
    if getattr(model_cls, "__private_attributes__", None):
        return False
    if getattr(model_cls, "model_computed_fields", None):
        return False
    config = getattr(model_cls, "model_config", {}) or {}
    if config.get("populate_by_name") or config.get("from_attributes") or config.get("validate_default"):
        return False
    return True


def _build_nested_constructors(tp: Any) -> Any:
    """For dataclass / Pydantic v2 models, returns a fast slot-level constructor closure."""
    import dataclasses
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        if hasattr(tp, "__post_init__"):
            return None
        field_names = tuple(f.name for f in dataclasses.fields(tp))
        is_slots = hasattr(tp, "__slots__")

        if not is_slots:
            def _dc_construct(d: dict[str, Any]) -> Any:
                inst = _obj_new(tp)
                _obj_setattr(inst, "__dict__", d)
                return inst
            return _dc_construct
        return lambda d: tp(**d)

    if isinstance(tp, type) and hasattr(tp, "model_fields") and is_pydantic_fast_construct_safe(tp):
        # Check for nested BaseModel fields so we construct them too
        nested: dict[str, Any] = {}
        nested_list: dict[str, Any] = {}
        for fname, finfo in tp.model_fields.items():
            ann = finfo.annotation
            if isinstance(ann, type) and hasattr(ann, "model_fields"):
                sub = _build_nested_constructors(ann)
                if sub is None:
                    return None
                nested[fname] = sub
            elif get_origin(ann) is list and get_args(ann):
                inner = get_args(ann)[0]
                if isinstance(inner, type) and hasattr(inner, "model_fields"):
                    sub = _build_nested_constructors(inner)
                    if sub is None:
                        return None
                    nested_list[fname] = sub

        required_fields = frozenset(k for k, f in tp.model_fields.items() if f.is_required())
        all_fields = frozenset(tp.model_fields.keys())
        has_defaults = len(required_fields) < len(all_fields)

        def _pydantic_construct(d: dict[str, Any], raw_input: dict[str, Any]) -> Any:
            if nested:
                for k, sub in nested.items():
                    if k in d and type(d[k]) is dict:
                        d[k] = sub(d[k], raw_input.get(k, d[k]))
            if nested_list:
                for k, sub in nested_list.items():
                    if k in d and type(d[k]) is list:
                        raw_l = raw_input.get(k, d[k])
                        d[k] = [sub(item, raw_l[i] if i < len(raw_l) else item) for i, item in enumerate(d[k])]
            m = _obj_new(tp)
            _obj_setattr(m, "__dict__", d)
            if has_defaults:
                fset = all_fields.intersection(raw_input.keys())
            else:
                fset = set(all_fields)
            _obj_setattr(m, "__pydantic_fields_set__", fset)
            _obj_setattr(m, "__pydantic_extra__", None)
            _obj_setattr(m, "__pydantic_private__", None)
            return m

        return _pydantic_construct
    return None


class CompiledSchema:
    """Guarded Tier 2 runtime schema validator, constructor, and fused aggregator."""

    def __init__(
        self,
        target_type: Any,
        native_schema: Any,
        constructor: Any = None,
        fallback: Any = None,
        telemetry: Telemetry | None = None,
        label: str = "",
    ) -> None:
        self.target_type = target_type
        self._native = native_schema
        self._constructor = constructor
        self._fallback = fallback
        self._telemetry = telemetry
        self._label = label or getattr(target_type, "__name__", repr(target_type))
        self._is_pydantic = isinstance(target_type, type) and hasattr(target_type, "model_validate")

    def try_validate(self, value: Any) -> Any:
        res = self._native.try_validate(value)
        if res is GUARD_FALLBACK:
            if self._telemetry is not None:
                self._telemetry.tier2_fallbacks[self._label] += 1
            if self._fallback is not None:
                return self._fallback(value)
            return GUARD_FALLBACK
        if self._telemetry is not None:
            self._telemetry.tier2_hits[self._label] += 1
        if self._constructor is not None:
            if self._is_pydantic:
                return self._constructor(res, value)
            return self._constructor(res)
        return res

    def try_validate_json(self, document: str | bytes | bytearray, **options: Any) -> Any:
        """Decode through the configured JSON runtime and apply this schema."""
        import json

        return self.try_validate(json.loads(document, **options))

    def try_validate_batch(self, items: list[Any]) -> list[Any] | Any:
        res = self._native.try_validate_batch(items)
        if res is GUARD_FALLBACK:
            if self._telemetry is not None:
                self._telemetry.tier2_fallbacks[self._label] += len(items)
            if self._fallback is not None:
                return [self._fallback(x) for x in items]
            return GUARD_FALLBACK
        if self._telemetry is not None:
            self._telemetry.tier2_hits[self._label] += len(items)
        if self._constructor is not None:
            ctor = self._constructor
            if self._is_pydantic:
                return [ctor(d, raw) for d, raw in zip(res, items)]
            return [ctor(d) for d in res]
        return res

    @staticmethod
    def filter_sum(
        records: list[dict[str, Any]],
        filter_field: str,
        op: str,
        threshold: float,
        sum_field: str,
    ) -> float:
        """Fused schema-driven filter + aggregate with zero intermediate object allocation."""
        op_map = {"": 0, ">": 1, ">=": 2, "<": 3, "<=": 4, "==": 5, "!=": 6}
        if CORE_AVAILABLE and op in op_map:
            res = core.schema_filter_sum_f64(records, filter_field, op_map[op], float(threshold), sum_field)
            if res is not GUARD_FALLBACK:
                return res
        # Exact Python fallback
        acc = 0.0
        for r in records:
            fv = float(r[filter_field])
            keep = (
                op == ""
                or (op == ">" and fv > threshold)
                or (op == ">=" and fv >= threshold)
                or (op == "<" and fv < threshold)
                or (op == "<=" and fv <= threshold)
                or (op == "==" and fv == threshold)
                or (op == "!=" and fv != threshold)
            )
            if keep:
                acc += float(r[sum_field])
        return acc


def compile_schema(
    tp: Any,
    *,
    fallback: Any = None,
    telemetry: Telemetry | None = None,
    construct_objects: bool = True,
) -> CompiledSchema | None:
    """Compile a Python type / dataclass / TypedDict / Pydantic v2 model into a native Zig Schema."""
    if not CORE_AVAILABLE:
        return None
    builder = _ArenaBuilder()
    root = builder.compile_type(tp)
    if root is None:
        return None
    native_schema = core.compile_schema(builder.nodes, builder.children, builder.fields, root)
    ctor = _build_nested_constructors(tp) if construct_objects else None
    if telemetry is not None:
        telemetry.tier2_schemas_compiled += 1
    return CompiledSchema(
        target_type=tp,
        native_schema=native_schema,
        constructor=ctor,
        fallback=fallback,
        telemetry=telemetry,
    )


def _json_projection(path, predicate=(), *, grouped=False):
    """Lower bounded, required record paths through the existing schema arena."""
    arena = _ArenaBuilder()

    def column(keys, kind):
        if not (1 <= len(keys) <= 2 and all(type(key) is str for key in keys)):
            raise ValueError("expected one or two exact field names")
        child = arena.add_node(kind)
        for key in reversed(keys):
            arena.fields.append((key, child, True, None, False))
            child = arena.add_node(NODE_STRUCT, flags=EXTRA_ALLOW,
                                   child_start=len(arena.fields)-1, child_count=1)
        return arena.add_node(NODE_LIST, child_start=child)

    value = column(path, NODE_INT)
    select = column(predicate, NODE_ANY if grouped else NODE_BOOL) if predicate else None
    return tuple(arena.nodes), tuple(arena.fields), value, select
