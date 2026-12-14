"""Bounded lowering for one complete record loop on CPython 3.12.

Registers 0..7 are freshly projected fields. Other registers hold numeric
literals, local copies, ordered arithmetic and loop-carried accumulators.
There is no arbitrary jump, call, object write or escaping field reference.
"""
from epona.native_loader import core, hook
from epona.tier3.fast_dis import get_instructions as _get_instructions

_CO_VARARGS = 0x04
_CO_VARKEYWORDS = 0x08
_CO_GENERATOR = 0x20
_CO_COROUTINE = 0x80
_CO_ITERABLE_COROUTINE = 0x100
_CO_ASYNC_GENERATOR = 0x200
_BAD_FLAGS = _CO_VARARGS | _CO_VARKEYWORDS | _CO_GENERATOR | _CO_COROUTINE | _CO_ITERABLE_COROUTINE | _CO_ASYNC_GENERATOR

_STR_METHODS = {"upper": 1, "lower": 2, "strip": 3}


class Decline(Exception):
    pass


def require(condition):
    if not condition:
        raise Decline


def instructions(code, *, allow_exc_len=0):
    require(code.co_argcount == 1 and not code.co_kwonlyargcount
            and len(code.co_exceptiontable) <= allow_exc_len
            and not code.co_freevars and not code.co_cellvars and len(code.co_code) <= 384
            and not code.co_flags & _BAD_FLAGS)
    ops = _get_instructions(code)
    require(ops[0].opname == "RESUME")
    if allow_exc_len == 0:
        require(ops[-1].opname == "RETURN_VALUE")
        return ops[1:-1]
    return ops[1:]


class Plan:
    def __init__(self, row):
        self.row = row
        self.kind = 1 if type(row) is dict else 2 if type(row) is tuple else 0
        if type(row) is float:
            self.kind = 3
        self.keys = []
        self.none_fields = set()
        self.raw_fields = set()
        self.builtin_regs = {}
        self.method = (None, None, None)
        self.initial = [0] * 32
        self.next_register = 8
        self.program = []
        self.locals = {}
        self.readonly = set()
        self.computed = set()

    def register(self, value=0):
        require(self.next_register < 32 and (type(value) is int or type(value) is float))
        index = self.next_register
        self.initial[index] = value
        self.next_register += 1
        return index

    def field(self, name, none_test=False, *, raw=False):
        require(type(name) is str)
        if name not in self.keys:
            require(len(self.keys) < 8)
            self.keys.append(name)
            if none_test:
                self.none_fields.add(name)
            if raw:
                self.raw_fields.add(name)
        require(none_test == (name in self.none_fields))
        require(raw == (name in self.raw_fields))
        return self.keys.index(name)

    def _read_field_access(self, ops, i, row_id, *, raw=False, allow_none_test=True):
        """Consume LOAD_FAST row_id + (LOAD_CONST k; BINARY_SUBSCR | LOAD_ATTR a) -> (field_idx, next_i)."""
        require(i < len(ops) and ops[i].opname == "LOAD_FAST" and ops[i].arg == row_id)
        i += 1
        if self.kind == 1:
            require(i + 1 < len(ops) and ops[i].opname == "LOAD_CONST" and ops[i + 1].opname == "BINARY_SUBSCR")
            name = ops[i].argval
            i += 2
        elif self.kind == 0:
            require(i < len(ops) and ops[i].opname == "LOAD_ATTR" and not (ops[i].arg & 1))
            name = ops[i].argval
            i += 1
        else:
            raise Decline
        test = (not raw and allow_none_test and i < len(ops)
                and ops[i].opname in ("POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"))
        return self.field(name, test, raw=raw), i

    def expression(self, ops, row_id, *, leaf=False, tail=False, prefix=False):
        """Consume an expression or a sequence of assignments on empty-stack edges."""
        stack = []
        i = 0
        pending = None
        continues = []
        while i < len(ops):
            ins = ops[i]
            if pending is not None and ins.offset >= pending[0]:
                target, branch = pending
                require(not stack and ins.offset == target)
                self.program[branch][1] = len(self.program)
                pending = None
            i += 1
            if ins.opname == "LOAD_GLOBAL" and (prefix or tail):
                require(ins.arg & 1 and ops[i].opname == "LOAD_FAST" and ops[i].arg == 0
                        and ops[i+1].opname == "CALL" and ops[i+1].arg == 1)
                name = ins.argval
                require(name == "len" or (name == "sum" and prefix and self.kind == 3))
                if name not in self.builtin_regs:
                    self.builtin_regs[name] = self.register()
                stack.append(self.builtin_regs[name])
                i += 2
            elif ins.opname == "LOAD_FAST":
                if ins.arg != row_id:
                    require(not leaf and ins.arg in self.locals)
                    stack.append(self.locals[ins.arg])
                    continue
                require(not tail)
                access = ops[i]
                i += 1
                if self.kind == 1:
                    require(access.opname == "LOAD_CONST" and ops[i].opname == "BINARY_SUBSCR")
                    i += 1
                    test = i < len(ops) and ops[i].opname in ("POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE")
                    stack.append(self.field(access.argval, test))
                else:
                    require(self.kind == 0 and access.opname == "LOAD_ATTR")
                    if access.arg & 1:
                        require(not leaf and self.method[0] is None and ops[i].opname == "CALL"
                                and ops[i].arg == 0)
                        i += 1
                        fn = hook._record_method(self.row, access.argval)
                        require(fn is not None)
                        code = fn.__code__
                        self.method = (access.argval, fn, code)
                        stack.append(self.expression(instructions(code), 0, leaf=True))
                    else:
                        stack.append(self.field(access.argval))
            elif ins.opname == "LOAD_CONST":
                stack.append(self.register(ins.argval))
            elif ins.opname == "BINARY_OP":
                operator = ins.argrepr.removesuffix("=")
                require(operator in ("+", "-", "*", "/"))
                b, a = stack.pop(), stack.pop()
                dst = self.register()
                self.program.append(["+-*/".index(operator), dst, a, b])
                self.computed.add(dst)
                stack.append(dst)
            elif ins.opname == "STORE_FAST" and not (leaf or tail or prefix):
                require(len(stack) == 1 and ins.arg not in self.readonly)
                if ins.arg not in self.locals:
                    require(pending is None)  # definition must dominate every use
                    self.locals[ins.arg] = self.register()
                source = stack.pop()
                # Direct assignment of a projected float can escape by identity.
                if ins.arg in self.accumulators:
                    require(source in self.computed)
                self.program.append([6, self.locals[ins.arg], source, 0])
            elif ins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE",
                                 "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE") and not (leaf or tail or prefix):
                require(len(stack) == 1 and pending is None and ins.argval > ins.offset)
                condition = stack.pop()
                if ins.opname.endswith("NONE"):
                    require(condition < len(self.keys) and self.keys[condition] in self.none_fields)
                op = 5 if ins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE") else 4
                target = ins.argval
                if ops[i].opname == "JUMP_BACKWARD":
                    require(ops[i].argval == self.header and ops[i+1].offset == target)
                    i += 1
                    continues.append(len(self.program))
                    self.program.append([op ^ 1, 0, condition, 0])
                    continue
                if ops[i].opname == "POP_TOP":
                    # 3.12 can duplicate the scalar epilogue at a break.
                    require(self.return_local is not None and ops[i+1].opname == "LOAD_FAST"
                            and ops[i+1].arg == self.return_local and ops[i+2].opname == "RETURN_VALUE"
                            and ops[i+3].offset == target)
                    self.program.append([7 + ((op ^ 1) - 4), 0, condition, 0])
                    i += 3
                    continue
                pending = target, len(self.program)
                self.program.append([op, 0, condition, 0])
            else:
                raise Decline
        if pending is not None:
            target, branch = pending
            require(target == self.backedge)
            self.program[branch][1] = len(self.program)
        for branch in continues:
            self.program[branch][1] = len(self.program)
        require(len(stack) == int(leaf or tail or prefix))
        if stack:
            return stack[0]

    def _parse_genexpr(self, gcode, *, expect_identity):
        """Parse one <genexpr> stage into (filter_ops_list, yield_ops_or_None)."""
        require(hasattr(gcode, "co_code") and gcode.co_argcount == 1
                and not gcode.co_kwonlyargcount and not gcode.co_freevars and not gcode.co_cellvars
                and (gcode.co_flags & _CO_GENERATOR)
                and not (gcode.co_flags & (_CO_VARARGS | _CO_VARKEYWORDS | _CO_COROUTINE | _CO_ASYNC_GENERATOR))
                and len(gcode.co_code) <= 256)
        gops = _get_instructions(gcode)
        require(len(gops) >= 12 and gops[0].opname == "RETURN_GENERATOR"
                and gops[1].opname == "POP_TOP" and gops[2].opname == "RESUME"
                and gops[3].opname == "LOAD_FAST" and gops[3].arg == 0
                and gops[4].opname == "FOR_ITER" and gops[5].opname == "STORE_FAST"
                and gops[5].arg == 1)
        header_off = gops[4].offset
        end_idx = next(j for j, op in enumerate(gops) if op.offset == gops[4].argval)
        require(gops[end_idx].opname == "END_FOR"
                and gops[end_idx + 1].opname == "RETURN_CONST" and gops[end_idx + 1].argval is None)
        yield_idx = next(j for j in range(6, end_idx) if gops[j].opname == "YIELD_VALUE")
        require(gops[yield_idx + 1].opname == "RESUME" and gops[yield_idx + 2].opname == "POP_TOP"
                and gops[yield_idx + 3].opname == "JUMP_BACKWARD"
                and gops[yield_idx + 3].argval == header_off
                and yield_idx + 4 == end_idx)
        # Split body[6:yield_idx] into filter guards (ending at the last JUMP_BACKWARD to header_off)
        # and the yielded expression.
        last_guard_end = 6
        for j in range(6, yield_idx):
            if gops[j].opname == "JUMP_BACKWARD" and gops[j].argval == header_off:
                last_guard_end = j + 1
        filter_ops = gops[6:last_guard_end]
        yield_ops = gops[last_guard_end:yield_idx]
        if expect_identity:
            require(len(yield_ops) == 1 and yield_ops[0].opname == "LOAD_FAST" and yield_ops[0].arg == 1)
            return filter_ops, None, header_off
        require(len(yield_ops) >= 1)
        return filter_ops, yield_ops, header_off

    def _emit_gen_filters(self, filter_ops, header_off, skip_branches):
        """Lower generator filter sequence into skip branches (all patched to end of body)."""
        i = 0
        while i < len(filter_ops):
            field_idx, i = self._read_field_access(filter_ops, i, 1)
            require(i < len(filter_ops))
            jins = filter_ops[i]
            i += 1
            require(jins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE",
                                    "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"))
            if jins.opname.endswith("NONE"):
                require(self.keys[field_idx] in self.none_fields)
            # Pattern A: POP_JUMP_IF_X -> next_stmt; JUMP_BACKWARD header
            if i < len(filter_ops) and filter_ops[i].opname == "JUMP_BACKWARD":
                require(filter_ops[i].argval == header_off)
                next_off = filter_ops[i + 1].offset if i + 1 < len(filter_ops) else None
                if next_off is not None:
                    require(jins.argval == next_off)
                i += 1
                # Jump to skip if condition does NOT take jins:
                # POP_JUMP_IF_TRUE/NONE -> pass when true/none (reg!=0) -> skip when reg==0 (op 4)
                # POP_JUMP_IF_FALSE/NOT_NONE -> pass when false/not-none (reg==0) -> skip when reg!=0 (op 5)
                skip_op = 4 if jins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE") else 5
                skip_branches.append(len(self.program))
                self.program.append([skip_op, 0, field_idx, 0])
            else:
                # Pattern B: POP_JUMP_IF_FALSE/NONE directly to JUMP_BACKWARD at end
                require(jins.argval > jins.offset)
                skip_op = 5 if jins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE") else 4
                skip_branches.append(len(self.program))
                self.program.append([skip_op, 0, field_idx, 0])

    def lower_gen_chain(self, ops, builtins):
        """Lower 1..4 chained non-escaping generator expressions consumed by sum(...)."""
        require(self.kind in (0, 1))
        stages = []
        cur_var = 0
        i = 0
        # Parse 0..3 intermediate `v = (r for r in prev if ...)` stages
        while i + 5 < len(ops) and ops[i].opname == "LOAD_CONST" and ops[i + 1].opname == "MAKE_FUNCTION":
            require(len(stages) < 3 and ops[i + 1].arg == 0
                    and ops[i + 2].opname == "LOAD_FAST" and ops[i + 2].arg == cur_var
                    and ops[i + 3].opname == "GET_ITER"
                    and ops[i + 4].opname == "CALL" and ops[i + 4].arg == 0
                    and ops[i + 5].opname == "STORE_FAST" and ops[i + 5].arg != 0)
            stages.append(ops[i].argval)
            cur_var = ops[i + 5].arg
            i += 6
        # Final stage: LOAD_GLOBAL sum; LOAD_CONST <genexpr>; MAKE_FUNCTION 0; LOAD_FAST cur_var; GET_ITER; CALL 0; CALL 1
        require(i + 7 == len(ops)
                and ops[i].opname == "LOAD_GLOBAL" and (ops[i].arg & 1) and ops[i].argval == "sum"
                and ops[i + 1].opname == "LOAD_CONST"
                and ops[i + 2].opname == "MAKE_FUNCTION" and ops[i + 2].arg == 0
                and ops[i + 3].opname == "LOAD_FAST" and ops[i + 3].arg == cur_var
                and ops[i + 4].opname == "GET_ITER"
                and ops[i + 5].opname == "CALL" and ops[i + 5].arg == 0
                and ops[i + 6].opname == "CALL" and ops[i + 6].arg == 1)
        final_gcode = ops[i + 1].argval

        acc_reg = self.register(0)
        skip_branches = []
        for gcode in stages:
            fops, _, hoff = self._parse_genexpr(gcode, expect_identity=True)
            self._emit_gen_filters(fops, hoff, skip_branches)
        fops, yops, hoff = self._parse_genexpr(final_gcode, expect_identity=False)
        self._emit_gen_filters(fops, hoff, skip_branches)

        # Lower yielded expression using expression(..., leaf=True)
        val_reg = self.expression(yops, 1, leaf=True)
        self.program.append([0, acc_reg, acc_reg, val_reg])  # acc += val
        end_pc = len(self.program)
        for br in skip_branches:
            self.program[br][1] = end_pc
        require(end_pc > 0 and self.keys)
        program = bytes(v for op in self.program for v in op)
        none_mask = sum(1 << self.keys.index(name) for name in self.none_fields)
        return hook._record_loop(core._record_step(), self.row, self.kind, tuple(self.keys),
                                 tuple(self.initial), program, end_pc, acc_reg, *self.method,
                                 none_mask, -1, -1, builtins, 0, 1)

    def _parse_str_or_num_expr(self, ops, row_id, *, allow_round=False, raw_str_only=False):
        """Parse a key or value expression in a comprehension."""
        if not ops:
            raise Decline
        # Optional outer round(inner_expr, const_int)
        if allow_round and ops[0].opname == "LOAD_GLOBAL" and (ops[0].arg & 1) and ops[0].argval == "round":
            require(len(ops) >= 4 and ops[-1].opname == "CALL" and ops[-1].arg == 2
                    and ops[-2].opname == "LOAD_CONST" and type(ops[-2].argval) is int)
            ndigits = ops[-2].argval
            val_reg = self.expression(ops[1:-2], row_id, leaf=True)
            return ("num", val_reg, ndigits)
        # Check raw string field + optional .upper() / .lower() / .strip()
        if ops[0].opname == "LOAD_FAST" and ops[0].arg == row_id:
            if self.kind == 1 and len(ops) == 5 and ops[1].opname == "LOAD_CONST" and ops[2].opname == "BINARY_SUBSCR":
                if ops[3].opname == "LOAD_ATTR" and (ops[3].arg & 1) and ops[3].argval in _STR_METHODS and ops[4].opname == "CALL" and ops[4].arg == 0:
                    fidx = self.field(ops[1].argval, raw=True)
                    return ("str", fidx, _STR_METHODS[ops[3].argval])
            elif self.kind == 0 and len(ops) == 4 and ops[1].opname == "LOAD_ATTR" and not (ops[1].arg & 1):
                if ops[2].opname == "LOAD_ATTR" and (ops[2].arg & 1) and ops[2].argval in _STR_METHODS and ops[3].opname == "CALL" and ops[3].arg == 0:
                    fidx = self.field(ops[1].argval, raw=True)
                    return ("str", fidx, _STR_METHODS[ops[2].argval])
            if raw_str_only:
                if self.kind == 1 and len(ops) == 3 and ops[1].opname == "LOAD_CONST" and ops[2].opname == "BINARY_SUBSCR":
                    fidx = self.field(ops[1].argval, raw=True)
                    return ("str", fidx, 0)
                if self.kind == 0 and len(ops) == 2 and ops[1].opname == "LOAD_ATTR" and not (ops[1].arg & 1):
                    fidx = self.field(ops[1].argval, raw=True)
                    return ("str", fidx, 0)
        if raw_str_only:
            raise Decline
        val_reg = self.expression(ops, row_id, leaf=True)
        return ("num", val_reg, None)

    def lower_comprehension(self, ops, builtins):
        """Lower CPython 3.12 PEP 709 inlined dict/list comprehension over records."""
        require(self.kind in (0, 1) and hasattr(hook, "_record_proj"))
        # Header: LOAD_FAST 0; GET_ITER; LOAD_FAST_AND_CLEAR r; SWAP 2; BUILD_MAP 0 / BUILD_LIST 0; SWAP 2; FOR_ITER -> end; STORE_FAST r
        require(len(ops) >= 18
                and ops[0].opname == "LOAD_FAST" and ops[0].arg == 0
                and ops[1].opname == "GET_ITER"
                and ops[2].opname == "LOAD_FAST_AND_CLEAR"
                and ops[3].opname == "SWAP" and ops[3].arg == 2
                and ops[4].opname in ("BUILD_MAP", "BUILD_LIST") and ops[4].arg == 0
                and ops[5].opname == "SWAP" and ops[5].arg == 2
                and ops[6].opname == "FOR_ITER"
                and ops[7].opname == "STORE_FAST" and ops[7].arg == ops[2].arg)
        proj_kind = 1 if ops[4].opname == "BUILD_MAP" else 2
        row_id = ops[2].arg
        header_off = ops[6].offset
        end_idx = next(j for j, op in enumerate(ops) if op.offset == ops[6].argval)
        require(ops[end_idx].opname == "END_FOR"
                and ops[end_idx - 1].opname == "JUMP_BACKWARD" and ops[end_idx - 1].argval == header_off)
        back_off = ops[end_idx - 1].offset
        # Verify exact PEP 709 tail & cleanup handler (no user try/except)
        tail = ops[end_idx + 1:]
        require(len(tail) == 8
                and tail[0].opname == "SWAP" and tail[0].arg == 2
                and tail[1].opname == "STORE_FAST" and tail[1].arg == row_id
                and tail[2].opname == "RETURN_VALUE"
                and tail[3].opname == "SWAP" and tail[3].arg == 2
                and tail[4].opname == "POP_TOP"
                and tail[5].opname == "SWAP" and tail[5].arg == 2
                and tail[6].opname == "STORE_FAST" and tail[6].arg == row_id
                and tail[7].opname == "RERAISE" and tail[7].arg == 0)

        body_ops = ops[8:end_idx - 1]
        emit_op = "MAP_ADD" if proj_kind == 1 else "LIST_APPEND"
        require(body_ops and body_ops[-1].opname == emit_op and body_ops[-1].arg == 2)
        body_ops = body_ops[:-1]

        # Extract prefix filter guards jumping to back_off
        i = 0
        skip_branches = []
        while i < len(body_ops):
            # Look ahead to see if this starts a guard jumping to back_off
            save_i = i
            try:
                # Peek without mutating self.keys unless confirmed guard
                if body_ops[i].opname != "LOAD_FAST" or body_ops[i].arg != row_id:
                    break
                if self.kind == 1:
                    if not (i + 3 < len(body_ops) and body_ops[i + 1].opname == "LOAD_CONST"
                            and body_ops[i + 2].opname == "BINARY_SUBSCR"):
                        break
                    jpos = i + 3
                else:
                    if not (i + 2 < len(body_ops) and body_ops[i + 1].opname == "LOAD_ATTR"
                            and not (body_ops[i + 1].arg & 1)):
                        break
                    jpos = i + 2
                jins = body_ops[jpos]
                if jins.opname not in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE",
                                       "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                    break
                if jins.argval != back_off:
                    break
            except IndexError:
                break
            field_idx, i = self._read_field_access(body_ops, save_i, row_id)
            jins = body_ops[i]
            i += 1
            if jins.opname.endswith("NONE"):
                require(self.keys[field_idx] in self.none_fields)
            skip_op = 5 if jins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE") else 4
            skip_branches.append(len(self.program))
            self.program.append([skip_op, 0, field_idx, 0])

        expr_ops = body_ops[i:]
        require(expr_ops)

        emit_reg = -1
        one_reg = -1
        if skip_branches:
            emit_reg = self.register(0)
            one_reg = self.register(1)

        if proj_kind == 1:
            # Split expr_ops into key_ops + val_ops at the exact stack-depth-1 boundary!
            # Trace stack depth of expr_ops to find where key completes (depth == 1) and value begins.
            split = None
            depth = 0
            for idx, ins in enumerate(expr_ops):
                opn = ins.opname
                if opn == "LOAD_FAST":
                    depth += 1
                elif opn == "LOAD_CONST":
                    depth += 1
                elif opn == "LOAD_GLOBAL":
                    depth += 2 if (ins.arg & 1) else 1
                elif opn == "LOAD_ATTR":
                    depth += 1 if (ins.arg & 1) else 0
                elif opn == "BINARY_SUBSCR" or opn == "BINARY_OP":
                    depth -= 1
                elif opn == "CALL":
                    depth -= ins.arg + 1
                else:
                    raise Decline
                if depth == 1 and idx + 1 < len(expr_ops):
                    split = idx + 1
            require(split is not None and depth == 2)
            k_kind, key_field, key_op = self._parse_str_or_num_expr(
                expr_ops[:split], row_id, allow_round=False, raw_str_only=True)
            require(k_kind == "str")
            v_info = self._parse_str_or_num_expr(
                expr_ops[split:], row_id, allow_round=True, raw_str_only=False)
        else:
            key_field = -1
            key_op = 0
            v_info = self._parse_str_or_num_expr(
                expr_ops, row_id, allow_round=True, raw_str_only=False)

        if v_info[0] == "num":
            val_reg, val_field, val_str_op, round_ndigits = v_info[1], -1, 0, v_info[2]
        else:
            val_reg, val_field, val_str_op, round_ndigits = -1, v_info[1], v_info[2], None

        if emit_reg >= 0:
            self.program.append([6, emit_reg, one_reg, 0])  # emit_reg = 1
        end_pc = len(self.program)
        for br in skip_branches:
            self.program[br][1] = end_pc

        require(self.keys)
        program = bytes(v for op in self.program for v in op)
        none_mask = sum(1 << self.keys.index(name) for name in self.none_fields)
        raw_mask = sum(1 << self.keys.index(name) for name in self.raw_fields)
        return hook._record_proj(
            core._record_step(), self.row, proj_kind, self.kind, tuple(self.keys),
            tuple(self.initial), program, none_mask, raw_mask, emit_reg,
            key_field, key_op, val_reg, val_field, val_str_op, round_ndigits, builtins,
        )

    def lower(self, ops, builtins):
        i = 0
        if ops[0].opname == "LOAD_GLOBAL":
            i = next(j for j, op in enumerate(ops) if op.opname == "STORE_FAST")
            require(ops[i].arg != 0)
            self.locals[ops[i].arg] = self.expression(ops[:i], None, prefix=True)
            self.readonly.add(ops[i].arg)
            i += 1
        prefix, self.program = self.program, []
        while ops[i].opname == "LOAD_CONST":
            value = ops[i].argval
            i += 1
            copies = 1
            if ops[i].opname == "COPY":
                require(ops[i].arg == 1)
                copies = 2
                i += 1
            for _ in range(copies):
                require(ops[i].opname == "STORE_FAST" and ops[i].arg and ops[i].arg not in self.locals)
                self.locals[ops[i].arg] = self.register(value)
                i += 1
        self.accumulators = accumulators = dict(self.locals)
        require(accumulators and ops[i].opname == "LOAD_FAST" and ops[i].arg == 0
                and ops[i+1].opname == "GET_ITER" and ops[i+2].opname == "FOR_ITER")
        self.header = ops[i+2].offset
        end = next(j for j, op in enumerate(ops) if op.offset == ops[i+2].argval)
        require(ops[end].opname == "END_FOR" and ops[end-1].opname == "JUMP_BACKWARD"
                and ops[end-1].argval == self.header)
        self.backedge = ops[end-1].offset
        i += 3
        row_id = None
        self.readonly.add(0)
        self.return_local = (ops[-1].arg if end + 2 == len(ops) and ops[-1].opname == "LOAD_FAST"
                             and ops[-1].arg in accumulators else None)
        if self.kind == 3:
            require(ops[i].opname == "STORE_FAST" and ops[i].arg not in self.locals
                    and ops[i].arg != 0 and any(op.opname == "LOAD_GLOBAL" for op in ops))
            self.readonly.add(ops[i].arg)
            self.locals[ops[i].arg] = self.field("value")
            i += 1
        elif self.kind == 2:
            require(ops[i].opname == "UNPACK_SEQUENCE" and 1 <= ops[i].arg <= 8)
            width = ops[i].arg
            i += 1
            for index in range(width):
                require(ops[i].opname == "STORE_FAST" and ops[i].arg and ops[i].arg not in self.locals)
                self.readonly.add(ops[i].arg)
                self.locals[ops[i].arg] = self.field(str(index))
                i += 1
        else:
            require(ops[i].opname == "STORE_FAST" and ops[i].arg and ops[i].arg not in self.locals)
            row_id = ops[i].arg
            self.readonly.add(row_id)
            i += 1
        self.expression(ops[i:end-1], row_id)
        body = len(self.program)
        self.locals = accumulators
        result = self.expression(ops[end+1:], None, tail=True)
        require(body and self.keys and (result in accumulators.values() or
                (len(self.program) > body and self.program[-1][1] == result)))
        program = bytes(v for op in prefix + self.program for v in op)
        none_mask = sum(1 << self.keys.index(name) for name in self.none_fields)
        return hook._record_loop(core._record_step(), self.row, self.kind, tuple(self.keys),
                                 tuple(self.initial), program, len(prefix) + body, result, *self.method,
                                 none_mask, self.builtin_regs.get("len", -1),
                                 self.builtin_regs.get("sum", -1), builtins, len(prefix))


def prepare(code, row, builtins, *, generator_fusion=True):
    if not hasattr(core, "_record_step"):
        return None
    if code.co_exceptiontable:
        try:
            ops = instructions(code, allow_exc_len=16)
            return Plan(row).lower_comprehension(ops, builtins)
        except (Decline, IndexError, StopIteration):
            return None
    try:
        ops = instructions(code)
    except (Decline, IndexError, StopIteration):
        return None
    if any(op.opname == "MAKE_FUNCTION" for op in ops):
        try:
            if not generator_fusion:
                return None
            return Plan(row).lower_gen_chain(ops, builtins)
        except (Decline, IndexError, StopIteration):
            return None
    try:
        return Plan(row).lower(ops, builtins)
    except (Decline, IndexError, StopIteration):
        return None
