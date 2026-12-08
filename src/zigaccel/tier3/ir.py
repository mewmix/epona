"""Compact typed SSA / CFG intermediate representation for Tier 3 specialization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from zigaccel.tier3.types import TypeKind


@dataclass
class IRInst:
    """Single typed IR operation writing to optional destination SSA register `dst`."""

    op: str
    dst: int | None = None
    ty: TypeKind = TypeKind.UNKNOWN
    args: tuple[Any, ...] = ()
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass
class IRTerminator:
    """Block terminator: jump, branch, or return."""

    op: str  # "jump" | "branch" | "return"
    targets: tuple[int, ...] = ()
    cond_reg: int | None = None
    ret_reg: int | None = None
    ret_regs: tuple[int, ...] = ()
    ret_ty: TypeKind = TypeKind.UNKNOWN


@dataclass
class IRBlock:
    id: int
    insts: list[IRInst] = field(default_factory=list)
    term: IRTerminator | None = None


@dataclass
class IRSlot:
    """Typed mutable local variable slot (corresponds to Python fast local or synthetic loop state)."""

    slot_id: int
    name: str
    ty: TypeKind
    is_param: bool = False
    is_fresh_list: bool = False
    is_char: bool = False


@dataclass
class IRFunction:
    name: str
    qualname: str
    params: list[IRSlot]
    slots: dict[int, IRSlot]
    blocks: dict[int, IRBlock]
    entry_block: int
    return_type: TypeKind
    return_tuple_types: tuple[TypeKind, ...] = ()
    watched_globals: set[str] = field(default_factory=set)
    # Captured during lifting, before compilation can release the GIL.
    dependencies: list[tuple[Any, str | None, Any]] = field(default_factory=list)
    # Complete lift-time assumptions revalidated under the GIL right before attach.
    lift_assumptions: list[tuple[str, Any, Any, Any]] = field(default_factory=list)
    stream_inputs: bool = False
    inlined_calls: int = 0
    uses_builtins: bool = False
    has_loop: bool = False
    is_recursive: bool = False
    can_release_gil: bool = True
    optimizations_applied: list[str] = field(default_factory=list)
    reg_types: dict[int, TypeKind] = field(default_factory=dict)
    next_reg: int = 0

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
