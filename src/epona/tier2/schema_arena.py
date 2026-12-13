"""Shared native schema arena format; no Python type introspection dependencies."""

from __future__ import annotations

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

class ArenaBuilder:
    def __init__(self) -> None:
        self.nodes: list[tuple[int, int, int, int, float, float, int, int]] = []
        self.children: list[int] = []
        self.fields: list[tuple[str, int, bool, object, bool]] = []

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


def _json_projection(path, predicate=(), *, grouped=False):
    """Lower bounded, required record paths through the existing schema arena."""
    arena = ArenaBuilder()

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
