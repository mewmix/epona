"""Bounded lowering for one complete record loop on CPython 3.12.

Registers 0..7 are freshly projected fields. Other registers hold numeric
literals, local copies, ordered arithmetic and loop-carried accumulators.
There is no arbitrary jump, call, object write or escaping field reference.
"""
import dis
import inspect

from epona.native_loader import core, hook


class Decline(Exception):
    pass


def require(condition):
    if not condition:
        raise Decline


def instructions(code):
    require(code.co_argcount == 1 and not code.co_kwonlyargcount and not code.co_exceptiontable
            and not code.co_freevars and not code.co_cellvars and len(code.co_code) <= 384
            and not code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS | inspect.CO_GENERATOR |
                                     inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR))
    ops = list(dis.get_instructions(code))
    require(ops[0].opname == "RESUME" and ops[-1].opname == "RETURN_VALUE")
    return ops[1:-1]


class Plan:
    def __init__(self, row):
        self.row = row
        self.kind = 1 if type(row) is dict else 2 if type(row) is tuple else 0
        self.keys = []
        self.method = (None, None, None)
        self.initial = [0] * 32
        self.next_register = 8
        self.program = []
        self.locals = {}
        self.readonly = set()
        self.computed = set()

    def register(self, value=0):
        require(self.next_register < 32 and type(value) in (int, float))
        index = self.next_register
        self.initial[index] = value
        self.next_register += 1
        return index

    def field(self, name):
        require(type(name) is str)
        if name not in self.keys:
            require(len(self.keys) < 8)
            self.keys.append(name)
        return self.keys.index(name)

    def expression(self, ops, row_id, *, leaf=False, tail=False):
        """Consume an expression or a sequence of assignments on empty-stack edges."""
        stack = []
        i = 0
        pending = None
        while i < len(ops):
            ins = ops[i]
            if pending is not None and ins.offset >= pending[0]:
                target, branch = pending
                require(not stack and ins.offset == target)
                self.program[branch][1] = len(self.program)
                pending = None
            i += 1
            if ins.opname == "LOAD_FAST":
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
                    stack.append(self.field(access.argval))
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
            elif ins.opname == "STORE_FAST" and not (leaf or tail):
                require(len(stack) == 1 and ins.arg not in self.readonly)
                if ins.arg not in self.locals:
                    require(pending is None)  # definition must dominate every use
                    self.locals[ins.arg] = self.register()
                source = stack.pop()
                # Direct assignment of a projected float can escape by identity.
                if ins.arg in self.accumulators:
                    require(source in self.computed)
                self.program.append([6, self.locals[ins.arg], source, 0])
            elif ins.opname in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE") and not (leaf or tail):
                require(len(stack) == 1 and pending is None and ins.argval > ins.offset)
                op = 5 if ins.opname == "POP_JUMP_IF_TRUE" else 4
                target = ins.argval
                if ops[i].opname == "JUMP_BACKWARD":
                    require(ops[i].argval == self.header and ops[i+1].offset == target)
                    i += 1
                    op ^= 1
                    target = self.backedge
                pending = target, len(self.program)
                self.program.append([op, 0, stack.pop(), 0])
            else:
                raise Decline
        if pending is not None:
            target, branch = pending
            require(target == self.backedge)
            self.program[branch][1] = len(self.program)
        require(len(stack) == int(leaf or tail))
        if stack:
            return stack[0]

    def lower(self, ops):
        i = 0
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
        if self.kind == 2:
            require(ops[i].opname == "UNPACK_SEQUENCE" and 1 <= ops[i].arg <= 8)
            width = ops[i].arg
            i += 1
            for index in range(width):
                require(ops[i].opname == "STORE_FAST" and ops[i].arg not in self.locals)
                self.readonly.add(ops[i].arg)
                self.locals[ops[i].arg] = self.field(str(index))
                i += 1
        else:
            require(ops[i].opname == "STORE_FAST" and ops[i].arg not in self.locals)
            row_id = ops[i].arg
            self.readonly.add(row_id)
            i += 1
        self.expression(ops[i:end-1], row_id)
        body = len(self.program)
        self.locals = accumulators
        result = self.expression(ops[end+1:], None, tail=True)
        require(body and self.keys and (result in accumulators.values() or
                (len(self.program) > body and self.program[-1][1] == result)))
        program = bytes(v for op in self.program for v in op)
        return hook._record_loop(core._record_step(), self.row, self.kind, tuple(self.keys),
                                 tuple(self.initial), program, body, result, *self.method)


def prepare(code, row):
    if not hasattr(core, "_record_step"):
        return None
    try:
        return Plan(row).lower(instructions(code))
    except (Decline, IndexError, StopIteration):
        return None
