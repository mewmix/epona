"""Compact typed SSA / CFG intermediate representation for Tier 3 specialization."""

from __future__ import annotations

from epona.tier3.types import TypeKind


# Positions of fresh list operands. Scalar slots and SSA registers share the
# same integer namespace in instruction arguments, so uses must be explicit.
_FRESH_LIST_OPERANDS = {
    "check_fresh_list": (0,),
    "list_new": (0,), "list_repeat": (0,), "list_range": (0,),
    "list_append": (0,), "list_rev_prefix": (0,),
    "alias_list": (0, 1), "list_copy": (0, 1),
    "fresh_list_len": (0,), "fresh_list_materialize": (0,),
    "fresh_list_sum_i64": (0,), "fresh_list_sum_f64": (0,),
    "fresh_list_get_i64": (0,), "fresh_list_get_f64": (0,),
    "fresh_list_set": (0,), "fresh_list_pop": (0,), "fresh_list_insert": (0,),
    "fresh_list_next": (1,),
}


class IRInst:
    """Single typed IR operation writing to optional destination SSA register `dst`."""

    __slots__ = ("op", "dst", "ty", "args", "attrs")

    def __init__(
        self,
        op: str,
        dst: int | None = None,
        ty: TypeKind = TypeKind.UNKNOWN,
        args: tuple[Any, ...] = (),
        attrs: dict[str, Any] | None = None,
    ) -> None:
        self.op = op
        self.dst = dst
        self.ty = ty
        self.args = args
        self.attrs = {} if attrs is None else attrs

    def fresh_list_slots(self) -> tuple[int, ...]:
        return tuple(self.args[i] for i in _FRESH_LIST_OPERANDS.get(self.op, ()))

    def __repr__(self) -> str:
        return f"IRInst(op={self.op!r}, dst={self.dst!r}, ty={self.ty!r}, args={self.args!r}, attrs={self.attrs!r})"


class IRTerminator:
    """Block terminator: jump, branch, or return."""

    __slots__ = ("op", "targets", "cond_reg", "ret_reg", "ret_regs", "ret_ty")

    def __init__(
        self,
        op: str,
        targets: tuple[int, ...] = (),
        cond_reg: int | None = None,
        ret_reg: int | None = None,
        ret_regs: tuple[int, ...] = (),
        ret_ty: TypeKind = TypeKind.UNKNOWN,
    ) -> None:
        self.op = op
        self.targets = targets
        self.cond_reg = cond_reg
        self.ret_reg = ret_reg
        self.ret_regs = ret_regs
        self.ret_ty = ret_ty


class IRBlock:
    __slots__ = ("id", "insts", "term")

    def __init__(self, id: int, insts: list[IRInst] | None = None, term: IRTerminator | None = None) -> None:
        self.id = id
        self.insts = [] if insts is None else insts
        self.term = term


class IRSlot:
    """Typed mutable local variable slot (corresponds to Python fast local or synthetic loop state)."""

    __slots__ = ("slot_id", "name", "ty", "is_param", "is_fresh_list", "is_char")

    def __init__(
        self,
        slot_id: int,
        name: str,
        ty: TypeKind,
        is_param: bool = False,
        is_fresh_list: bool = False,
        is_char: bool = False,
    ) -> None:
        self.slot_id = slot_id
        self.name = name
        self.ty = ty
        self.is_param = is_param
        self.is_fresh_list = is_fresh_list
        self.is_char = is_char


class IRFunction:
    __slots__ = (
        "name", "qualname", "params", "slots", "blocks", "entry_block",
        "return_type", "return_tuple_types", "watched_globals", "dependencies",
        "lift_assumptions", "stream_inputs", "inlined_calls", "uses_builtins",
        "has_loop", "is_recursive", "can_release_gil", "optimizations_applied",
        "reg_types", "next_reg", "requires_vm",
    )

    def __init__(
        self,
        name: str,
        qualname: str,
        params: list[IRSlot],
        slots: dict[int, IRSlot],
        blocks: dict[int, IRBlock],
        entry_block: int,
        return_type: TypeKind,
        return_tuple_types: tuple[TypeKind, ...] = (),
        watched_globals: set[str] | None = None,
        dependencies: list[tuple[Any, str | None, Any]] | None = None,
        lift_assumptions: list[tuple[str, Any, Any, Any]] | None = None,
        stream_inputs: bool = False,
        inlined_calls: int = 0,
        uses_builtins: bool = False,
        has_loop: bool = False,
        is_recursive: bool = False,
        can_release_gil: bool = True,
        optimizations_applied: list[str] | None = None,
        reg_types: dict[int, TypeKind] | None = None,
        next_reg: int = 0,
    ) -> None:
        self.name = name
        self.qualname = qualname
        self.params = params
        self.slots = slots
        self.blocks = blocks
        self.entry_block = entry_block
        self.return_type = return_type
        self.return_tuple_types = return_tuple_types
        self.watched_globals = set() if watched_globals is None else watched_globals
        self.dependencies = [] if dependencies is None else dependencies
        self.lift_assumptions = [] if lift_assumptions is None else lift_assumptions
        self.stream_inputs = stream_inputs
        self.inlined_calls = inlined_calls
        self.uses_builtins = uses_builtins
        self.has_loop = has_loop
        self.is_recursive = is_recursive
        self.can_release_gil = can_release_gil
        self.optimizations_applied = [] if optimizations_applied is None else optimizations_applied
        self.reg_types = {} if reg_types is None else reg_types
        self.next_reg = next_reg
        self.requires_vm = False

    def new_reg(self, ty: TypeKind) -> int:
        r = self.next_reg
        self.next_reg += 1
        self.reg_types[r] = ty
        return r

    def dump(self) -> str:
        lines = [
            f"fn {self.qualname}("
            + ", ".join(f"{p.name}: {p.ty.value}" for p in self.params)
            + f") -> {self.return_type.value}:"
        ]
        if self.optimizations_applied:
            lines.append(f"  ; opts={self.optimizations_applied} gil_free={self.can_release_gil}")
        for bid in sorted(self.blocks):
            blk = self.blocks[bid]
            lines.append(f"  bb{bid}:")
            for inst in blk.insts:
                lhs = f"%{inst.dst}: {inst.ty.value} = " if inst.dst is not None else ""
                a = ", ".join(repr(x) for x in inst.args)
                extra = f" {inst.attrs}" if inst.attrs else ""
                lines.append(f"    {lhs}{inst.op}({a}){extra}")
            if blk.term:
                t = blk.term
                if t.op == "return":
                    lines.append(f"    return %{t.ret_reg} ({t.ret_ty.value})")
                elif t.op == "jump":
                    lines.append(f"    jump bb{t.targets[0]}")
                elif t.op == "branch":
                    lines.append(f"    branch %{t.cond_reg} ? bb{t.targets[0]} : bb{t.targets[1]}")
        return "\n".join(lines)
