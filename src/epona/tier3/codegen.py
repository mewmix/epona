"""Standalone, header-free Zig 0.14 code generator from Tier 3 Typed IR.

Generates a self-contained `.zig` file exporting `epona_entry` with:
  - Direct CPython C API `extern fn` declarations (no 50k-line Python.h parse -> fast builds)
  - Strict exact-type argument guards and stack-first contiguous list/tuple unboxing
  - Overflow-checked i64 arithmetic, exact Python floor-div & modulo, divide-by-zero deopt
  - Exact Python negative indexing + bounds checks -> clean deopt before any side effect
  - Fresh local array allocation & mutation (`[val] * n`, `arr[i] = v`, `arr.append(v)`)
  - Static tuple returns (`PyTuple_New`) and self-recursion with recursion-depth guard
  - Optional GIL release (`PyEval_SaveThread` / `PyEval_RestoreThread`) around native loops
"""

from __future__ import annotations

import sys

from epona.tier3.ir import IRFunction, IRInst
from epona.tier3.types import TypeKind

_PREAMBLE_HEADER = """const std = @import("std");

pub const PyObject = extern struct {
    ob_refcnt: isize,
    ob_type: *anyopaque,
};
pub const Obj = ?*PyObject;
const SeqView = struct { obj: *PyObject, len: usize };
"""

_PREAMBLE_POSIX_API = """
extern var PyLong_Type: u8;
extern var PyFloat_Type: u8;
extern var PyBool_Type: u8;
extern var PyList_Type: u8;
extern var PyTuple_Type: u8;
extern var PyBytes_Type: u8;
extern var PyByteArray_Type: u8;
extern var PyUnicode_Type: u8;
extern var _Py_NoneStruct: PyObject;
extern var _Py_TrueStruct: PyObject;
extern var _Py_FalseStruct: PyObject;

inline fn pyTypeLong() *u8 { return &PyLong_Type; }
inline fn pyTypeFloat() *u8 { return &PyFloat_Type; }
inline fn pyTypeBool() *u8 { return &PyBool_Type; }
inline fn pyTypeList() *u8 { return &PyList_Type; }
inline fn pyTypeTuple() *u8 { return &PyTuple_Type; }
inline fn pyTypeBytes() *u8 { return &PyBytes_Type; }
inline fn pyTypeByteArray() *u8 { return &PyByteArray_Type; }
inline fn pyTypeUnicode() *u8 { return &PyUnicode_Type; }
inline fn pyNone() *PyObject { return &_Py_NoneStruct; }
inline fn pyTrue() *PyObject { return &_Py_TrueStruct; }
inline fn pyFalse() *PyObject { return &_Py_FalseStruct; }

extern fn PyLong_FromLongLong(v: c_longlong) Obj;
extern fn PyLong_AsLongLongAndOverflow(obj: *PyObject, overflow: *c_int) c_longlong;
extern fn PyLong_AsDouble(obj: *PyObject) f64;
extern fn PyFloat_FromDouble(v: f64) Obj;
extern fn PyFloat_AsDouble(obj: *PyObject) f64;
extern fn PyList_Size(obj: *PyObject) isize;
extern fn PyList_GetItem(obj: *PyObject, idx: isize) Obj;
extern fn PyList_New(len: isize) Obj;
extern fn PyList_SetItem(obj: *PyObject, idx: isize, item: *PyObject) c_int;
extern fn PyTuple_Size(obj: *PyObject) isize;
extern fn PyTuple_GetItem(obj: *PyObject, idx: isize) Obj;
extern fn PyTuple_New(len: isize) Obj;
extern fn PyTuple_SetItem(obj: *PyObject, idx: isize, item: *PyObject) c_int;
extern fn PyBytes_AsStringAndSize(obj: *PyObject, buf: *[*]const u8, len: *isize) c_int;
extern fn PyByteArray_AsString(obj: *PyObject) [*]const u8;
extern fn PyByteArray_Size(obj: *PyObject) isize;
extern fn PyUnicode_AsUTF8AndSize(obj: *PyObject, len: *isize) ?[*]const u8;
extern fn PyEval_SaveThread() ?*anyopaque;
extern fn PyEval_RestoreThread(tstate: ?*anyopaque) void;
extern fn Py_IncRef(obj: *PyObject) void;
extern fn Py_DecRef(obj: *PyObject) void;
extern fn PyErr_Occurred() Obj;
extern fn PyErr_Clear() void;
"""


def _build_windows_api_preamble(py_major: int, py_minor: int) -> str:
    dll = f"python{py_major}{py_minor}.dll"
    dll_d = f"python{py_major}{py_minor}_d.dll"
    return f"""
const _win = struct {{
    extern "kernel32" fn GetModuleHandleA(lpModuleName: ?[*:0]const u8) callconv(.winapi) ?*anyopaque;
    extern "kernel32" fn GetProcAddress(hModule: *anyopaque, lpProcName: [*:0]const u8) callconv(.winapi) ?*anyopaque;

    var ready: bool = false;
    var p_PyLong_Type: *u8 = undefined;
    var p_PyFloat_Type: *u8 = undefined;
    var p_PyBool_Type: *u8 = undefined;
    var p_PyList_Type: *u8 = undefined;
    var p_PyTuple_Type: *u8 = undefined;
    var p_PyBytes_Type: *u8 = undefined;
    var p_PyByteArray_Type: *u8 = undefined;
    var p_PyUnicode_Type: *u8 = undefined;
    var p_NoneStruct: *PyObject = undefined;
    var p_TrueStruct: *PyObject = undefined;
    var p_FalseStruct: *PyObject = undefined;

    var f_PyLong_FromLongLong: *const fn (c_longlong) callconv(.C) Obj = undefined;
    var f_PyLong_AsLongLongAndOverflow: *const fn (*PyObject, *c_int) callconv(.C) c_longlong = undefined;
    var f_PyLong_AsDouble: *const fn (*PyObject) callconv(.C) f64 = undefined;
    var f_PyFloat_FromDouble: *const fn (f64) callconv(.C) Obj = undefined;
    var f_PyFloat_AsDouble: *const fn (*PyObject) callconv(.C) f64 = undefined;
    var f_PyList_Size: *const fn (*PyObject) callconv(.C) isize = undefined;
    var f_PyList_GetItem: *const fn (*PyObject, isize) callconv(.C) Obj = undefined;
    var f_PyList_New: *const fn (isize) callconv(.C) Obj = undefined;
    var f_PyList_SetItem: *const fn (*PyObject, isize, *PyObject) callconv(.C) c_int = undefined;
    var f_PyTuple_Size: *const fn (*PyObject) callconv(.C) isize = undefined;
    var f_PyTuple_GetItem: *const fn (*PyObject, isize) callconv(.C) Obj = undefined;
    var f_PyTuple_New: *const fn (isize) callconv(.C) Obj = undefined;
    var f_PyTuple_SetItem: *const fn (*PyObject, isize, *PyObject) callconv(.C) c_int = undefined;
    var f_PyBytes_AsStringAndSize: *const fn (*PyObject, *[*]const u8, *isize) callconv(.C) c_int = undefined;
    var f_PyByteArray_AsString: *const fn (*PyObject) callconv(.C) [*]const u8 = undefined;
    var f_PyByteArray_Size: *const fn (*PyObject) callconv(.C) isize = undefined;
    var f_PyUnicode_AsUTF8AndSize: *const fn (*PyObject, *isize) callconv(.C) ?[*]const u8 = undefined;
    var f_PyEval_SaveThread: *const fn () callconv(.C) ?*anyopaque = undefined;
    var f_PyEval_RestoreThread: *const fn (?*anyopaque) callconv(.C) void = undefined;
    var f_Py_IncRef: *const fn (*PyObject) callconv(.C) void = undefined;
    var f_Py_DecRef: *const fn (*PyObject) callconv(.C) void = undefined;
    var f_PyErr_Occurred: *const fn () callconv(.C) Obj = undefined;
    var f_PyErr_Clear: *const fn () callconv(.C) void = undefined;

    noinline fn init() bool {{
        const h = GetModuleHandleA("{dll}") orelse GetModuleHandleA("{dll_d}") orelse GetModuleHandleA(null) orelse return false;
        p_PyLong_Type = @ptrCast(GetProcAddress(h, "PyLong_Type") orelse return false);
        p_PyFloat_Type = @ptrCast(GetProcAddress(h, "PyFloat_Type") orelse return false);
        p_PyBool_Type = @ptrCast(GetProcAddress(h, "PyBool_Type") orelse return false);
        p_PyList_Type = @ptrCast(GetProcAddress(h, "PyList_Type") orelse return false);
        p_PyTuple_Type = @ptrCast(GetProcAddress(h, "PyTuple_Type") orelse return false);
        p_PyBytes_Type = @ptrCast(GetProcAddress(h, "PyBytes_Type") orelse return false);
        p_PyByteArray_Type = @ptrCast(GetProcAddress(h, "PyByteArray_Type") orelse return false);
        p_PyUnicode_Type = @ptrCast(GetProcAddress(h, "PyUnicode_Type") orelse return false);
        p_NoneStruct = @ptrCast(@alignCast(GetProcAddress(h, "_Py_NoneStruct") orelse return false));
        p_TrueStruct = @ptrCast(@alignCast(GetProcAddress(h, "_Py_TrueStruct") orelse return false));
        p_FalseStruct = @ptrCast(@alignCast(GetProcAddress(h, "_Py_FalseStruct") orelse return false));

        f_PyLong_FromLongLong = @ptrCast(@alignCast(GetProcAddress(h, "PyLong_FromLongLong") orelse return false));
        f_PyLong_AsLongLongAndOverflow = @ptrCast(@alignCast(GetProcAddress(h, "PyLong_AsLongLongAndOverflow") orelse return false));
        f_PyLong_AsDouble = @ptrCast(@alignCast(GetProcAddress(h, "PyLong_AsDouble") orelse return false));
        f_PyFloat_FromDouble = @ptrCast(@alignCast(GetProcAddress(h, "PyFloat_FromDouble") orelse return false));
        f_PyFloat_AsDouble = @ptrCast(@alignCast(GetProcAddress(h, "PyFloat_AsDouble") orelse return false));
        f_PyList_Size = @ptrCast(@alignCast(GetProcAddress(h, "PyList_Size") orelse return false));
        f_PyList_GetItem = @ptrCast(@alignCast(GetProcAddress(h, "PyList_GetItem") orelse return false));
        f_PyList_New = @ptrCast(@alignCast(GetProcAddress(h, "PyList_New") orelse return false));
        f_PyList_SetItem = @ptrCast(@alignCast(GetProcAddress(h, "PyList_SetItem") orelse return false));
        f_PyTuple_Size = @ptrCast(@alignCast(GetProcAddress(h, "PyTuple_Size") orelse return false));
        f_PyTuple_GetItem = @ptrCast(@alignCast(GetProcAddress(h, "PyTuple_GetItem") orelse return false));
        f_PyTuple_New = @ptrCast(@alignCast(GetProcAddress(h, "PyTuple_New") orelse return false));
        f_PyTuple_SetItem = @ptrCast(@alignCast(GetProcAddress(h, "PyTuple_SetItem") orelse return false));
        f_PyBytes_AsStringAndSize = @ptrCast(@alignCast(GetProcAddress(h, "PyBytes_AsStringAndSize") orelse return false));
        f_PyByteArray_AsString = @ptrCast(@alignCast(GetProcAddress(h, "PyByteArray_AsString") orelse return false));
        f_PyByteArray_Size = @ptrCast(@alignCast(GetProcAddress(h, "PyByteArray_Size") orelse return false));
        f_PyUnicode_AsUTF8AndSize = @ptrCast(@alignCast(GetProcAddress(h, "PyUnicode_AsUTF8AndSize") orelse return false));
        f_PyEval_SaveThread = @ptrCast(@alignCast(GetProcAddress(h, "PyEval_SaveThread") orelse return false));
        f_PyEval_RestoreThread = @ptrCast(@alignCast(GetProcAddress(h, "PyEval_RestoreThread") orelse return false));
        f_Py_IncRef = @ptrCast(@alignCast(GetProcAddress(h, "Py_IncRef") orelse return false));
        f_Py_DecRef = @ptrCast(@alignCast(GetProcAddress(h, "Py_DecRef") orelse return false));
        f_PyErr_Occurred = @ptrCast(@alignCast(GetProcAddress(h, "PyErr_Occurred") orelse return false));
        f_PyErr_Clear = @ptrCast(@alignCast(GetProcAddress(h, "PyErr_Clear") orelse return false));
        ready = true;
        return true;
    }}
}};

inline fn pyTypeLong() *u8 {{ return _win.p_PyLong_Type; }}
inline fn pyTypeFloat() *u8 {{ return _win.p_PyFloat_Type; }}
inline fn pyTypeBool() *u8 {{ return _win.p_PyBool_Type; }}
inline fn pyTypeList() *u8 {{ return _win.p_PyList_Type; }}
inline fn pyTypeTuple() *u8 {{ return _win.p_PyTuple_Type; }}
inline fn pyTypeBytes() *u8 {{ return _win.p_PyBytes_Type; }}
inline fn pyTypeByteArray() *u8 {{ return _win.p_PyByteArray_Type; }}
inline fn pyTypeUnicode() *u8 {{ return _win.p_PyUnicode_Type; }}
inline fn pyNone() *PyObject {{ return _win.p_NoneStruct; }}
inline fn pyTrue() *PyObject {{ return _win.p_TrueStruct; }}
inline fn pyFalse() *PyObject {{ return _win.p_FalseStruct; }}

inline fn PyLong_FromLongLong(v: c_longlong) Obj {{ return _win.f_PyLong_FromLongLong(v); }}
inline fn PyLong_AsLongLongAndOverflow(obj: *PyObject, overflow: *c_int) c_longlong {{ return _win.f_PyLong_AsLongLongAndOverflow(obj, overflow); }}
inline fn PyLong_AsDouble(obj: *PyObject) f64 {{ return _win.f_PyLong_AsDouble(obj); }}
inline fn PyFloat_FromDouble(v: f64) Obj {{ return _win.f_PyFloat_FromDouble(v); }}
inline fn PyFloat_AsDouble(obj: *PyObject) f64 {{ return _win.f_PyFloat_AsDouble(obj); }}
inline fn PyList_Size(obj: *PyObject) isize {{ return _win.f_PyList_Size(obj); }}
inline fn PyList_GetItem(obj: *PyObject, idx: isize) Obj {{ return _win.f_PyList_GetItem(obj, idx); }}
inline fn PyList_New(len: isize) Obj {{ return _win.f_PyList_New(len); }}
inline fn PyList_SetItem(obj: *PyObject, idx: isize, item: *PyObject) c_int {{ return _win.f_PyList_SetItem(obj, idx, item); }}
inline fn PyTuple_Size(obj: *PyObject) isize {{ return _win.f_PyTuple_Size(obj); }}
inline fn PyTuple_GetItem(obj: *PyObject, idx: isize) Obj {{ return _win.f_PyTuple_GetItem(obj, idx); }}
inline fn PyTuple_New(len: isize) Obj {{ return _win.f_PyTuple_New(len); }}
inline fn PyTuple_SetItem(obj: *PyObject, idx: isize, item: *PyObject) c_int {{ return _win.f_PyTuple_SetItem(obj, idx, item); }}
inline fn PyBytes_AsStringAndSize(obj: *PyObject, buf: *[*]const u8, len: *isize) c_int {{ return _win.f_PyBytes_AsStringAndSize(obj, buf, len); }}
inline fn PyByteArray_AsString(obj: *PyObject) [*]const u8 {{ return _win.f_PyByteArray_AsString(obj); }}
inline fn PyByteArray_Size(obj: *PyObject) isize {{ return _win.f_PyByteArray_Size(obj); }}
inline fn PyUnicode_AsUTF8AndSize(obj: *PyObject, len: *isize) ?[*]const u8 {{ return _win.f_PyUnicode_AsUTF8AndSize(obj, len); }}
inline fn PyEval_SaveThread() ?*anyopaque {{ return _win.f_PyEval_SaveThread(); }}
inline fn PyEval_RestoreThread(tstate: ?*anyopaque) void {{ _win.f_PyEval_RestoreThread(tstate); }}
inline fn Py_IncRef(obj: *PyObject) void {{ _win.f_Py_IncRef(obj); }}
inline fn Py_DecRef(obj: *PyObject) void {{ _win.f_Py_DecRef(obj); }}
inline fn PyErr_Occurred() Obj {{ return _win.f_PyErr_Occurred(); }}
inline fn PyErr_Clear() void {{ _win.f_PyErr_Clear(); }}
"""


_PREAMBLE_HELPERS = """
inline fn isExact(o: *PyObject, tp: *u8) bool {
    return o.ob_type == @as(*anyopaque, @ptrCast(tp));
}

inline fn unboxI64(o: *PyObject) ?i64 {
    if (!isExact(o, pyTypeLong())) return null;
    var ov: c_int = 0;
    const v = PyLong_AsLongLongAndOverflow(o, &ov);
    if (ov != 0) return null;
    if (v == -1 and PyErr_Occurred() != null) {
        PyErr_Clear();
        return null;
    }
    return @intCast(v);
}

inline fn unboxF64(o: *PyObject) ?f64 {
    if (isExact(o, pyTypeFloat())) return PyFloat_AsDouble(o);
    return null;
}

inline fn unboxBool(o: *PyObject) ?bool {
    if (!isExact(o, pyTypeBool())) return null;
    return o == pyTrue();
}

inline fn pyFloorDiv(a: i64, b: i64) ?i64 {
    if (b == 0) return null;
    if (a == std.math.minInt(i64) and b == -1) return null;
    return @divFloor(a, b);
}

inline fn pyMod(a: i64, b: i64) ?i64 {
    if (b == 0) return null;
    if (a == std.math.minInt(i64) and b == -1) return 0;
    const r = @rem(a, b);
    if (r != 0 and ((r < 0) != (b < 0))) return r + b;
    return r;
}

inline fn pyF64FloorDiv(a: f64, b: f64) ?f64 {
    if (b == 0.0) return null;
    const mod = @rem(a, b);
    var div = (a - mod) / b;
    if (mod != 0.0 and ((b < 0.0) != (mod < 0.0))) div -= 1.0;
    if (div == 0.0) return std.math.copysign(@as(f64, 0.0), a / b);
    const floored = @floor(div);
    return if (div - floored > 0.5) floored + 1.0 else floored;
}

inline fn pyF64Mod(a: f64, b: f64) ?f64 {
    if (b == 0.0) return null;
    const r = @rem(a, b);
    if (r == 0.0) return std.math.copysign(@as(f64, 0.0), b);
    if (r != 0.0 and ((r < 0.0) != (b < 0.0))) return r + b;
    return r;
}

inline fn pyI64Pow(base_in: i64, exp_in: i64) ?i64 {
    if (exp_in < 0) return null;
    var res: i64 = 1;
    var base: i64 = base_in;
    var exp: u64 = @intCast(exp_in);
    while (exp > 0) {
        if ((exp & 1) != 0) {
            const m = @mulWithOverflow(res, base);
            if (m[1] != 0) return null;
            res = m[0];
        }
        exp >>= 1;
        if (exp > 0) {
            const m2 = @mulWithOverflow(base, base);
            if (m2[1] != 0) return null;
            base = m2[0];
        }
    }
    return res;
}

inline fn pyIndex(idx: i64, len_u: usize) ?usize {
    const n: i64 = @intCast(len_u);
    const adj = if (idx < 0) idx + n else idx;
    if (adj < 0 or adj >= n) return null;
    return @intCast(adj);
}

inline fn pyCmpI64F64(a: i64, b: f64) ?std.math.Order {
    if (std.math.isNan(b)) return null;
    if (b < -9223372036854775808.0) return .gt;
    if (b >= 9223372036854775808.0) return .lt;
    const fl = @floor(b);
    const fi: i64 = @intFromFloat(fl);
    if (fl == b) return std.math.order(a, fi);
    return if (a <= fi) .lt else .gt;
}
"""


_BOXED_SEQUENCES = {TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64}


def _zig_ty(ty: TypeKind, stream=False) -> str:
    if stream and ty in _BOXED_SEQUENCES:
        return "SeqView"
    return {
        TypeKind.I64: "i64",
        TypeKind.F64: "f64",
        TypeKind.BOOL: "bool",
        TypeKind.NONE: "void",
        TypeKind.BYTES: "[]const u8",
        TypeKind.BYTEARRAY: "[]const u8",
        TypeKind.STR: "[]const u8",
        TypeKind.LIST_I64: "[]const i64",
        TypeKind.LIST_F64: "[]const f64",
        TypeKind.TUPLE_I64: "[]const i64",
        TypeKind.TUPLE_F64: "[]const f64",
    }[ty]


def _zig_default(ty: TypeKind, stream=False) -> str:
    if stream and ty in _BOXED_SEQUENCES:
        return "undefined"
    return {
        TypeKind.I64: "0",
        TypeKind.F64: "0.0",
        TypeKind.BOOL: "false",
        TypeKind.NONE: "{}",
        TypeKind.BYTES: "&.{}",
        TypeKind.BYTEARRAY: "&.{}",
        TypeKind.STR: "&.{}",
        TypeKind.LIST_I64: "&.{}",
        TypeKind.LIST_F64: "&.{}",
        TypeKind.TUPLE_I64: "&.{}",
        TypeKind.TUPLE_F64: "&.{}",
    }[ty]


def _emit_body_switch(ir: IRFunction, lines: list[str], *, indent: str, is_recursive_inner: bool, stream: bool = False) -> None:
    ind = indent + "    "
    ind2 = indent + "        "
    lines.append(f"{indent}sw: switch (@as(u32, {ir.entry_block})) {{")

    def emit_inst(inst: IRInst) -> None:
        op = inst.op
        d = inst.dst
        a = inst.args
        if op == "const_i64":
            lines.append(f"{ind2}r_{d} = {int(a[0])};")
        elif op == "const_f64":
            lines.append(f"{ind2}r_{d} = {repr(float(a[0]))};")
        elif op == "const_bool":
            lines.append(f"{ind2}r_{d} = {'true' if a[0] else 'false'};")
        elif op == "const_none":
            pass
        elif op == "load_slot":
            if ir.slots[int(a[0])].ty != TypeKind.NONE:
                lines.append(f"{ind2}r_{d} = s_{int(a[0])};")
        elif op == "store_slot":
            if ir.slots[int(a[0])].ty != TypeKind.NONE:
                lines.append(f"{ind2}s_{int(a[0])} = r_{int(a[1])};")
        elif op == "cast_i64_to_f64":
            lines.append(f"{ind2}r_{d} = @floatFromInt(r_{int(a[0])});")
        elif op == "f64_to_i64_trunc":
            lines.append(f"{ind2}if (!std.math.isFinite(r_{int(a[0])}) or r_{int(a[0])} < -9.2233720368547758e18 or r_{int(a[0])} >= 9.2233720368547758e18) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @intFromFloat(@trunc(r_{int(a[0])}));")
        elif op == "i64_to_bool":
            lines.append(f"{ind2}r_{d} = (r_{int(a[0])} != 0);")
        elif op == "f64_to_bool":
            lines.append(f"{ind2}r_{d} = (r_{int(a[0])} != 0.0);")
        elif op == "bool_not":
            lines.append(f"{ind2}r_{d} = !r_{int(a[0])};")
        elif op == "i64_add":
            lines.append(f"{ind2}{{ const ov = @addWithOverflow(r_{a[0]}, r_{a[1]}); if (ov[1] != 0) {{ deopt.* = true; break :sw; }} r_{d} = ov[0]; }}")
        elif op == "i64_sub":
            lines.append(f"{ind2}{{ const ov = @subWithOverflow(r_{a[0]}, r_{a[1]}); if (ov[1] != 0) {{ deopt.* = true; break :sw; }} r_{d} = ov[0]; }}")
        elif op == "i64_mul":
            lines.append(f"{ind2}{{ const ov = @mulWithOverflow(r_{a[0]}, r_{a[1]}); if (ov[1] != 0) {{ deopt.* = true; break :sw; }} r_{d} = ov[0]; }}")
        elif op == "i64_floordiv":
            lines.append(f"{ind2}r_{d} = pyFloorDiv(r_{a[0]}, r_{a[1]}) orelse {{ deopt.* = true; break :sw; }};")
        elif op == "i64_mod":
            lines.append(f"{ind2}r_{d} = pyMod(r_{a[0]}, r_{a[1]}) orelse {{ deopt.* = true; break :sw; }};")
        elif op == "i64_pow":
            lines.append(f"{ind2}r_{d} = pyI64Pow(r_{a[0]}, r_{a[1]}) orelse {{ deopt.* = true; break :sw; }};")
        elif op == "i64_bitand":
            lines.append(f"{ind2}r_{d} = r_{a[0]} & r_{a[1]};")
        elif op == "i64_bitor":
            lines.append(f"{ind2}r_{d} = r_{a[0]} | r_{a[1]};")
        elif op == "i64_bitxor":
            lines.append(f"{ind2}r_{d} = r_{a[0]} ^ r_{a[1]};")
        elif op == "i64_lshift":
            lines.append(f"{ind2}if (r_{a[1]} < 0 or r_{a[1]} >= 63) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}{{ const sh: u6 = @intCast(r_{a[1]}); const res = r_{a[0]} << sh; if ((res >> sh) != r_{a[0]}) {{ deopt.* = true; break :sw; }} r_{d} = res; }}")
        elif op == "i64_rshift":
            lines.append(f"{ind2}if (r_{a[1]} < 0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = if (r_{a[1]} >= 63) (if (r_{a[0]} < 0) -1 else 0) else (r_{a[0]} >> @intCast(r_{a[1]}));")
        elif op == "i64_neg":
            lines.append(f"{ind2}if (r_{a[0]} == std.math.minInt(i64)) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = -r_{a[0]};")
        elif op == "i64_invert":
            lines.append(f"{ind2}r_{d} = ~r_{a[0]};")
        elif op == "i64_abs":
            lines.append(f"{ind2}if (r_{a[0]} == std.math.minInt(i64)) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = if (r_{a[0]} < 0) -r_{a[0]} else r_{a[0]};")
        elif op == "i64_min":
            lines.append(f"{ind2}r_{d} = @min(r_{a[0]}, r_{a[1]});")
        elif op == "i64_max":
            lines.append(f"{ind2}r_{d} = @max(r_{a[0]}, r_{a[1]});")
        elif op == "f64_add":
            lines.append(f"{ind2}r_{d} = r_{a[0]} + r_{a[1]};")
        elif op == "f64_sub":
            lines.append(f"{ind2}r_{d} = r_{a[0]} - r_{a[1]};")
        elif op == "f64_mul":
            lines.append(f"{ind2}r_{d} = r_{a[0]} * r_{a[1]};")
        elif op == "f64_div":
            lines.append(f"{ind2}if (r_{a[1]} == 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = r_{a[0]} / r_{a[1]};")
        elif op == "f64_floordiv":
            lines.append(f"{ind2}r_{d} = pyF64FloorDiv(r_{a[0]}, r_{a[1]}) orelse {{ deopt.* = true; break :sw; }};")
        elif op == "f64_mod":
            lines.append(f"{ind2}r_{d} = pyF64Mod(r_{a[0]}, r_{a[1]}) orelse {{ deopt.* = true; break :sw; }};")
        elif op == "f64_pow":
            lines.append(f"{ind2}if (r_{a[0]} < 0.0 and @floor(r_{a[1]}) != r_{a[1]}) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}if (r_{a[0]} == 0.0 and r_{a[1]} < 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = std.math.pow(f64, r_{a[0]}, r_{a[1]});")
        elif op == "f64_neg":
            lines.append(f"{ind2}r_{d} = -r_{a[0]};")
        elif op == "f64_abs":
            lines.append(f"{ind2}r_{d} = @abs(r_{a[0]});")
        elif op == "f64_min":
            lines.append(f"{ind2}r_{d} = if (r_{a[1]} < r_{a[0]}) r_{a[1]} else r_{a[0]};")
        elif op == "f64_max":
            lines.append(f"{ind2}r_{d} = if (r_{a[1]} > r_{a[0]}) r_{a[1]} else r_{a[0]};")
        elif op in ("i64_lt", "i64_le", "i64_eq", "i64_ne", "i64_gt", "i64_ge",
                    "f64_lt", "f64_le", "f64_eq", "f64_ne", "f64_gt", "f64_ge",
                    "bool_eq", "bool_ne"):
            sym = {"lt": "<", "le": "<=", "eq": "==", "ne": "!=", "gt": ">", "ge": ">="}[op.split("_")[1]]
            lines.append(f"{ind2}r_{d} = (r_{a[0]} {sym} r_{a[1]});")
        elif op in ("i64_f64_lt", "i64_f64_le", "i64_f64_eq", "i64_f64_ne", "i64_f64_gt", "i64_f64_ge",
                    "f64_i64_lt", "f64_i64_le", "f64_i64_eq", "f64_i64_ne", "f64_i64_gt", "f64_i64_ge"):
            is_if = op.startswith("i64_f64_")
            cmp_kind = op.rsplit("_", 1)[1]
            # If f64_i64, swap order: (f OP i) <=> (i FLIPPED_OP f)
            if not is_if:
                cmp_kind = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le", "eq": "eq", "ne": "ne"}[cmp_kind]
            ia, fb = (a[0], a[1]) if is_if else (a[1], a[0])
            ord_expr = {
                "lt": "ord_v == .lt",
                "le": "ord_v != .gt",
                "eq": "ord_v == .eq",
                "ne": "ord_v != .eq",
                "gt": "ord_v == .gt",
                "ge": "ord_v != .lt",
            }[cmp_kind]
            nan_res = "true" if cmp_kind == "ne" else "false"
            lines.append(
                f"{ind2}r_{d} = if (pyCmpI64F64(r_{ia}, r_{fb})) |ord_v| ({ord_expr}) else {nan_res};"
            )
        elif op == "math_sqrt":
            lines.append(f"{ind2}if (r_{a[0]} < 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @sqrt(r_{a[0]});")
        elif op == "math_sin":
            lines.append(f"{ind2}r_{d} = @sin(r_{a[0]});")
        elif op == "math_cos":
            lines.append(f"{ind2}r_{d} = @cos(r_{a[0]});")
        elif op == "math_tan":
            lines.append(f"{ind2}r_{d} = @tan(r_{a[0]});")
        elif op == "math_asin":
            lines.append(f"{ind2}if (r_{a[0]} < -1.0 or r_{a[0]} > 1.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = std.math.asin(r_{a[0]});")
        elif op == "math_acos":
            lines.append(f"{ind2}if (r_{a[0]} < -1.0 or r_{a[0]} > 1.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = std.math.acos(r_{a[0]});")
        elif op == "math_atan":
            lines.append(f"{ind2}r_{d} = std.math.atan(r_{a[0]});")
        elif op == "math_atan2":
            lines.append(f"{ind2}r_{d} = std.math.atan2(r_{a[0]}, r_{a[1]});")
        elif op == "math_radians":
            lines.append(f"{ind2}r_{d} = r_{a[0]} * (std.math.pi / 180.0);")
        elif op == "math_degrees":
            lines.append(f"{ind2}r_{d} = r_{a[0]} * (180.0 / std.math.pi);")
        elif op == "math_exp":
            lines.append(f"{ind2}r_{d} = @exp(r_{a[0]});")
            lines.append(f"{ind2}if (std.math.isInf(r_{d}) and !std.math.isInf(r_{a[0]})) {{ deopt.* = true; break :sw; }}")
        elif op == "math_log":
            lines.append(f"{ind2}if (r_{a[0]} <= 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @log(r_{a[0]});")
        elif op == "math_log2":
            lines.append(f"{ind2}if (r_{a[0]} <= 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @log2(r_{a[0]});")
        elif op == "math_log10":
            lines.append(f"{ind2}if (r_{a[0]} <= 0.0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @log10(r_{a[0]});")
        elif op == "math_fabs":
            lines.append(f"{ind2}r_{d} = @abs(r_{a[0]});")
        elif op == "math_floor":
            lines.append(f"{ind2}if (!std.math.isFinite(r_{a[0]})) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @intFromFloat(@floor(r_{a[0]}));")
        elif op == "math_ceil":
            lines.append(f"{ind2}if (!std.math.isFinite(r_{a[0]})) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}r_{d} = @intFromFloat(@ceil(r_{a[0]}));")
        elif op == "math_hypot":
            lines.append(f"{ind2}r_{d} = std.math.hypot(r_{a[0]}, r_{a[1]});")
        elif op == "self_call":
            cargs = ", ".join([*(f"r_{x}" for x in a), "depth + 1", "deopt"])
            lines.append(f"{ind2}r_{d} = za_inner({cargs});")
            lines.append(f"{ind2}if (deopt.*) break :sw;")
        elif op == "seq_len":
            lines.append(f"{ind2}r_{d} = @intCast(r_{a[0]}.len);")
        elif op == "fresh_list_len":
            lines.append(f"{ind2}r_{d} = @intCast(fl_{a[0]}.items.len);")
        elif op in ("seq_get_i64", "seq_get_f64"):
            lines.append(f"{ind2}{{ const ui = pyIndex(r_{a[1]}, r_{a[0]}.len) orelse {{ deopt.* = true; break :sw; }}; r_{d} = r_{a[0]}[ui]; }}")
        elif op == "bytes_get_u8":
            lines.append(f"{ind2}{{ const ui = pyIndex(r_{a[1]}, r_{a[0]}.len) orelse {{ deopt.* = true; break :sw; }}; r_{d} = @intCast(r_{a[0]}[ui]); }}")
        elif op in ("fresh_list_get_i64", "fresh_list_get_f64"):
            lines.append(f"{ind2}{{ const ui = pyIndex(r_{a[1]}, fl_{a[0]}.items.len) orelse {{ deopt.* = true; break :sw; }}; r_{d} = fl_{a[0]}.items[ui]; }}")
        elif op == "fresh_list_set":
            lines.append(f"{ind2}{{ const ui = pyIndex(r_{a[1]}, fl_{a[0]}.items.len) orelse {{ deopt.* = true; break :sw; }}; fl_{a[0]}.items[ui] = r_{a[2]}; }}")
        elif op == "seq_sum_i64":
            lines.append(f"{ind2}{{ var acc: i128 = 0; for (r_{a[0]}) |v| acc += @as(i128, v); if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) {{ deopt.* = true; break :sw; }} r_{d} = @intCast(acc); }}")
        elif op == "seq_sum_f64":
            lines.append(f"{ind2}{{ var acc: f64 = 0.0; for (r_{a[0]}) |v| acc += v; r_{d} = acc; }}")
        elif op == "range_init":
            idx_s, stop_s, step_s, st_r, sp_r, step_r = a
            lines.append(f"{ind2}if (r_{step_r} == 0) {{ deopt.* = true; break :sw; }}")
            lines.append(f"{ind2}s_{idx_s} = r_{st_r}; s_{stop_s} = r_{sp_r}; s_{step_s} = r_{step_r};")
        elif op == "range_has_next":
            idx_s, stop_s, step_s = a
            lines.append(f"{ind2}r_{d} = if (s_{step_s} > 0) (s_{idx_s} < s_{stop_s}) else (s_{idx_s} > s_{stop_s});")
        elif op == "range_next":
            idx_s, step_s = a
            lines.append(f"{ind2}r_{d} = s_{idx_s};")
            lines.append(f"{ind2}{{ const ov = @addWithOverflow(s_{idx_s}, s_{step_s}); if (ov[1] != 0) {{ s_{idx_s} = if (s_{step_s} > 0) std.math.maxInt(i64) else std.math.minInt(i64); }} else {{ s_{idx_s} = ov[0]; }} }}")
        elif op == "seq_has_next":
            idx_s, stop_s = a
            lines.append(f"{ind2}r_{d} = (s_{idx_s} < s_{stop_s});")
        elif op == "fresh_list_next":
            idx_s, fl_sid = a
            cond_r = inst.attrs["cond_reg"]
            lines.append(f"{ind2}if (r_{cond_r}) {{ r_{d} = fl_{fl_sid}.items[@intCast(s_{idx_s})]; s_{idx_s} += 1; }}")
        elif op in ("seq_next", "zip_next_0", "zip_next_1"):
            idx_s, src_r = a
            cond_r = inst.attrs["cond_reg"]
            src_ty = inst.attrs["src_ty"]
            index = f"@intCast(s_{idx_s})"
            value = f"r_{src_r}[{index}]"
            if stream and src_ty in _BOXED_SEQUENCES:
                get = "PyList_GetItem" if src_ty in (TypeKind.LIST_I64, TypeKind.LIST_F64) else "PyTuple_GetItem"
                unbox = "unboxI64" if src_ty.element_type == TypeKind.I64 else "unboxF64"
                value = (f"{unbox}({get}(r_{src_r}.obj, {index}) orelse "
                         "{ PyErr_Clear(); deopt.* = true; break :sw; }) "
                         "orelse { deopt.* = true; break :sw; }")
            elif src_ty in (TypeKind.BYTES, TypeKind.BYTEARRAY, TypeKind.STR):
                value = f"@intCast({value})"
            advance = "" if op == "zip_next_0" else f" s_{idx_s} += 1;"
            lines.append(f"{ind2}if (r_{cond_r}) {{ r_{d} = {value};{advance} }}")
        elif op == "enum_next_cnt":
            cnt_s = a[0]
            cond_r = inst.attrs["cond_reg"]
            lines.append(f"{ind2}if (r_{cond_r}) {{ r_{d} = s_{cnt_s}; s_{cnt_s} += 1; }}")
        elif op == "list_new":
            lines.append(f"{ind2}fl_{a[0]}.clearRetainingCapacity();")
        elif op == "list_repeat":
            lsid, val_r, n_r = a
            lines.append(f"{ind2}{{ const cnt: usize = if (r_{n_r} <= 0) 0 else @intCast(r_{n_r}); fl_{lsid}.clearRetainingCapacity(); fl_{lsid}.appendNTimes(alloc, r_{val_r}, cnt) catch {{ deopt.* = true; break :sw; }}; }}")
        elif op == "list_append":
            lines.append(f"{ind2}fl_{a[0]}.append(alloc, r_{a[1]}) catch {{ deopt.* = true; break :sw; }};")
        elif op == "alias_list":
            lines.append(f"{ind2}fl_{a[0]} = fl_{a[1]}; fl_{a[1]} = .{{}};")
        elif op == "fresh_list_materialize":
            lines.append(f"{ind2}r_{d} = fl_{a[0]}.items;")
        elif op == "fresh_list_sum_i64":
            lines.append(f"{ind2}{{ var acc: i128 = 0; for (fl_{a[0]}.items) |v| acc += @as(i128, v); if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) {{ deopt.* = true; break :sw; }} r_{d} = @intCast(acc); }}")
        elif op == "fresh_list_sum_f64":
            lines.append(f"{ind2}{{ var acc: f64 = 0.0; for (fl_{a[0]}.items) |v| acc += v; r_{d} = acc; }}")
        else:
            raise ValueError(f"codegen unsupported IR op: {op}")

    for bid in sorted(ir.blocks):
        blk = ir.blocks[bid]
        lines.append(f"{ind}{bid} => {{")
        for inst in blk.insts:
            emit_inst(inst)
        term = blk.term
        assert term is not None
        if term.op == "jump":
            lines.append(f"{ind2}continue :sw {term.targets[0]};")
        elif term.op == "branch":
            lines.append(f"{ind2}if (r_{term.cond_reg}) continue :sw {term.targets[0]} else continue :sw {term.targets[1]};")
        elif term.op == "deopt":
            lines.append(f"{ind2}deopt.* = true;")
            lines.append(f"{ind2}break :sw;")
        elif term.op == "return":
            if ir.return_tuple_types:
                for ti, rr in enumerate(term.ret_regs):
                    lines.append(f"{ind2}ret_tup_{ti} = r_{rr};")
                lines.append(f"{ind2}break :sw;")
            elif ir.return_type == TypeKind.NONE:
                lines.append(f"{ind2}break :sw;")
            elif ir.return_type in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                lines.append(f"{ind2}ret_slice = r_{term.ret_reg};")
                lines.append(f"{ind2}break :sw;")
            elif is_recursive_inner:
                lines.append(f"{ind2}return r_{term.ret_reg};")
            else:
                lines.append(f"{ind2}ret_val = r_{term.ret_reg};")
                lines.append(f"{ind2}break :sw;")
        lines.append(f"{ind}}},")

    lines.append(f"{ind}else => unreachable,")
    lines.append(f"{indent}}}")


def generate_zig_source(
    ir: IRFunction,
    *,
    enable_gil_release: bool = True,
    gil_release_min_work: int = 2048,
    target_platform: str | None = None,
) -> str:
    """Emit standalone Zig 0.14 source code for a specialized IRFunction."""
    plat = target_platform or sys.platform
    is_win = plat == "win32"
    api_preamble = (
        _build_windows_api_preamble(sys.version_info[0], sys.version_info[1])
        if is_win
        else _PREAMBLE_POSIX_API
    )
    lines: list[str] = [_PREAMBLE_HEADER + api_preamble + _PREAMBLE_HELPERS]
    lines.append(f"// Specialized Tier 3 Zig kernel for {ir.qualname}")

    stream = ir.stream_inputs
    needs_alloc = not stream and any(
        p.ty in (TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64)
        for p in ir.params
    ) or any(slot.is_fresh_list for slot in ir.slots.values())

    # If recursive, emit a pure internal Zig function `za_inner` called from `epona_entry`
    if ir.is_recursive:
        if ir.return_type not in (TypeKind.I64, TypeKind.F64, TypeKind.BOOL):
            raise ValueError("recursive codegen supports scalar return types only")
        psig = ", ".join(
            [*(f"p_{p.slot_id}: {_zig_ty(p.ty)}" for p in ir.params), "depth: u32", "deopt: *bool"]
        )
        rty_z = _zig_ty(ir.return_type)
        max_rec_depth = 400 if is_win else 900
        lines.append(f"fn za_inner({psig}) {rty_z} {{")
        lines.append(f"    if (depth > {max_rec_depth}) {{ deopt.* = true; return {_zig_default(ir.return_type)}; }}")
        for p in ir.params:
            lines.append(f"    var s_{p.slot_id}: {_zig_ty(p.ty)} = p_{p.slot_id}; _ = &s_{p.slot_id};")
        for sid, slot in sorted(ir.slots.items()):
            if slot.is_param:
                continue
            lines.append(f"    var s_{sid}: {_zig_ty(slot.ty)} = {_zig_default(slot.ty)}; _ = &s_{sid};")
        for r, rty in sorted(ir.reg_types.items()):
            if rty in (TypeKind.UNKNOWN, TypeKind.NONE):
                continue
            lines.append(f"    var r_{r}: {_zig_ty(rty)} = {_zig_default(rty)}; _ = &r_{r};")
        _emit_body_switch(ir, lines, indent="    ", is_recursive_inner=True)
        lines.append(f"    return {_zig_default(ir.return_type)};")
        lines.append("}")
        lines.append("")

    lines.append("pub export fn epona_entry(")
    lines.append("    args: [*]const *PyObject,")
    lines.append("    nargs: isize,")
    lines.append("    _: ?*PyObject,")
    lines.append("    guard_failed: *c_int,")
    lines.append(") callconv(.C) Obj {")
    lines.append("    guard_failed.* = 0;")
    if is_win:
        lines.append("    if (!_win.ready) {")
        lines.append("        if (!_win.init()) { guard_failed.* = 1; return null; }")
        lines.append("    }")
    lines.append(f"    if (nargs != {len(ir.params)}) {{ guard_failed.* = 1; return null; }}")
    if needs_alloc:
        alloc_expr = "std.heap.page_allocator" if is_win else "std.heap.c_allocator"
        lines.append(f"    const alloc = {alloc_expr};")

    # 1. Unbox parameter slots with strict exact-type guards
    for i, p in enumerate(ir.params):
        sid = p.slot_id
        if p.ty == TypeKind.I64:
            lines.append(f"    var s_{sid}: i64 = unboxI64(args[{i}]) orelse {{ guard_failed.* = 1; return null; }};")
        elif p.ty == TypeKind.F64:
            lines.append(f"    var s_{sid}: f64 = unboxF64(args[{i}]) orelse {{ guard_failed.* = 1; return null; }};")
        elif p.ty == TypeKind.BOOL:
            lines.append(f"    var s_{sid}: bool = unboxBool(args[{i}]) orelse {{ guard_failed.* = 1; return null; }};")
        elif p.ty == TypeKind.BYTES:
            lines.append(f"    if (!isExact(args[{i}], pyTypeBytes())) {{ guard_failed.* = 1; return null; }}")
            lines.append(f"    var bptr_{sid}: [*]const u8 = undefined;")
            lines.append(f"    var blen_{sid}: isize = 0;")
            lines.append(f"    if (PyBytes_AsStringAndSize(args[{i}], &bptr_{sid}, &blen_{sid}) < 0) {{ PyErr_Clear(); guard_failed.* = 1; return null; }}")
            lines.append(f"    var s_{sid}: []const u8 = bptr_{sid}[0..@intCast(blen_{sid})];")
        elif p.ty == TypeKind.BYTEARRAY:
            lines.append(f"    if (!isExact(args[{i}], pyTypeByteArray())) {{ guard_failed.* = 1; return null; }}")
            lines.append(f"    const blen_{sid}: usize = @intCast(PyByteArray_Size(args[{i}]));")
            lines.append(f"    var s_{sid}: []const u8 = PyByteArray_AsString(args[{i}])[0..blen_{sid}];")
        elif p.ty == TypeKind.STR:
            lines.append(f"    if (!isExact(args[{i}], pyTypeUnicode())) {{ guard_failed.* = 1; return null; }}")
            lines.append(f"    var slen_{sid}: isize = 0;")
            lines.append(f"    const sptr_{sid} = PyUnicode_AsUTF8AndSize(args[{i}], &slen_{sid}) orelse {{ PyErr_Clear(); guard_failed.* = 1; return null; }};")
            lines.append(f"    const s_{sid}_raw = sptr_{sid}[0..@intCast(slen_{sid})];")
            lines.append(f"    for (s_{sid}_raw) |ch| {{ if (ch >= 128) {{ guard_failed.* = 1; return null; }} }}")
            lines.append(f"    var s_{sid}: []const u8 = s_{sid}_raw;")
        elif p.ty in (TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64):
            is_list = p.ty in (TypeKind.LIST_I64, TypeKind.LIST_F64)
            is_i64 = p.ty in (TypeKind.LIST_I64, TypeKind.TUPLE_I64)
            tp_fn = "pyTypeList()" if is_list else "pyTypeTuple()"
            sz_fn = "PyList_Size" if is_list else "PyTuple_Size"
            get_fn = "PyList_GetItem" if is_list else "PyTuple_GetItem"
            elem_z = "i64" if is_i64 else "f64"
            unbox_fn = "unboxI64" if is_i64 else "unboxF64"
            lines.append(f"    if (!isExact(args[{i}], {tp_fn})) {{ guard_failed.* = 1; return null; }}")
            lines.append(f"    const n_{sid}: usize = @intCast({sz_fn}(args[{i}]));")
            if stream:
                lines.append(f"    var s_{sid} = SeqView{{ .obj = args[{i}], .len = n_{sid} }};")
                lines.append(f"    _ = &s_{sid};")
                continue
            lines.append(f"    var stk_{sid}: [512]{elem_z} = undefined;")
            lines.append(f"    var heap_{sid}: ?[]{elem_z} = null;")
            lines.append(f"    const buf_{sid}: []{elem_z} = if (n_{sid} <= 512) stk_{sid}[0..n_{sid}] else blk_{sid}: {{")
            lines.append(f"        heap_{sid} = alloc.alloc({elem_z}, n_{sid}) catch {{ guard_failed.* = 1; return null; }};")
            lines.append(f"        break :blk_{sid} heap_{sid}.?;")
            lines.append("    };")
            lines.append(f"    defer if (heap_{sid}) |h| alloc.free(h);")
            lines.append(f"    for (0..n_{sid}) |ui| {{")
            lines.append(f"        const item = {get_fn}(args[{i}], @intCast(ui)) orelse {{ guard_failed.* = 1; return null; }};")
            lines.append(f"        buf_{sid}[ui] = {unbox_fn}(item) orelse {{ guard_failed.* = 1; return null; }};")
            lines.append("    }")
            lines.append(f"    var s_{sid}: []const {elem_z} = buf_{sid};")
        else:
            raise ValueError(f"codegen unsupported param type {p.ty}")
        lines.append(f"    _ = &s_{sid};")

    work = [f"s_{p.slot_id}.len" for p in ir.params if p.ty.is_sequence]
    if not work:
        work = [f"s_{p.slot_id}" for p in ir.params if p.ty == TypeKind.I64]
    do_gil = enable_gil_release and ir.can_release_gil and bool(work) and not stream
    if do_gil:
        threshold = max(0, gil_release_min_work)
        release_if = " or ".join(f"{size} >= {threshold}" for size in work)
    lines.append("    var deopt_flag: bool = false;")
    lines.append("    var deopt: *bool = &deopt_flag;")
    lines.append("    _ = &deopt;")

    if ir.is_recursive:
        cargs = ", ".join([*(f"s_{p.slot_id}" for p in ir.params), "0", "deopt"])
        if do_gil:
            lines.append(f"    const gil_state = if ({release_if}) PyEval_SaveThread() else null;")
        lines.append(f"    const ret_val = za_inner({cargs});")
        if do_gil:
            lines.append("    if (gil_state) |state| PyEval_RestoreThread(state);")
    else:
        for sid, slot in sorted(ir.slots.items()):
            if slot.is_param:
                continue
            if slot.is_fresh_list:
                elem_z = "i64" if slot.ty == TypeKind.LIST_I64 else "f64"
                lines.append(f"    var fl_{sid} = std.ArrayListUnmanaged({elem_z}){{}};")
                lines.append(f"    defer fl_{sid}.deinit(alloc);")
            else:
                lines.append(f"    var s_{sid}: {_zig_ty(slot.ty, stream)} = {_zig_default(slot.ty, stream)}; _ = &s_{sid};")
        for r, rty in sorted(ir.reg_types.items()):
            if rty in (TypeKind.UNKNOWN, TypeKind.NONE):
                continue
            lines.append(f"    var r_{r}: {_zig_ty(rty, stream)} = {_zig_default(rty, stream)}; _ = &r_{r};")

        if ir.return_tuple_types:
            for ti, tty in enumerate(ir.return_tuple_types):
                lines.append(f"    var ret_tup_{ti}: {_zig_ty(tty)} = {_zig_default(tty)}; _ = &ret_tup_{ti};")
        elif ir.return_type in (TypeKind.LIST_I64, TypeKind.LIST_F64):
            elem_z = "i64" if ir.return_type == TypeKind.LIST_I64 else "f64"
            lines.append(f"    var ret_slice: []const {elem_z} = &.{{}}; _ = &ret_slice;")
        elif ir.return_type != TypeKind.NONE:
            lines.append(f"    var ret_val: {_zig_ty(ir.return_type)} = {_zig_default(ir.return_type)}; _ = &ret_val;")

        if do_gil:
            lines.append(f"    const gil_state = if ({release_if}) PyEval_SaveThread() else null;")
        _emit_body_switch(ir, lines, indent="    ", is_recursive_inner=False, stream=stream)
        if do_gil:
            lines.append("    if (gil_state) |state| PyEval_RestoreThread(state);")

    lines.append("    if (deopt_flag) { guard_failed.* = 1; return null; }")

    # Materialize return value
    if ir.return_tuple_types:
        lines.append(f"    const tup = PyTuple_New({len(ir.return_tuple_types)}) orelse return null;")
        for ti, tty in enumerate(ir.return_tuple_types):
            if tty == TypeKind.I64:
                lines.append(f"    const ti_{ti} = PyLong_FromLongLong(@intCast(ret_tup_{ti})) orelse {{ Py_DecRef(tup); return null; }};")
            elif tty == TypeKind.F64:
                lines.append(f"    const ti_{ti} = PyFloat_FromDouble(ret_tup_{ti}) orelse {{ Py_DecRef(tup); return null; }};")
            else:
                lines.append(f"    const ti_{ti}: *PyObject = if (ret_tup_{ti}) pyTrue() else pyFalse();")
                lines.append(f"    Py_IncRef(ti_{ti});")
            lines.append(f"    _ = PyTuple_SetItem(tup, {ti}, ti_{ti});")
        lines.append("    return tup;")
    elif ir.return_type == TypeKind.I64:
        lines.append("    return PyLong_FromLongLong(@intCast(ret_val));")
    elif ir.return_type == TypeKind.F64:
        lines.append("    return PyFloat_FromDouble(ret_val);")
    elif ir.return_type == TypeKind.BOOL:
        lines.append("    const bobj: *PyObject = if (ret_val) pyTrue() else pyFalse();")
        lines.append("    Py_IncRef(bobj);")
        lines.append("    return bobj;")
    elif ir.return_type == TypeKind.NONE:
        lines.append("    Py_IncRef(pyNone());")
        lines.append("    return pyNone();")
    elif ir.return_type in (TypeKind.LIST_I64, TypeKind.LIST_F64):
        box_fn = "PyLong_FromLongLong(@intCast(v))" if ir.return_type == TypeKind.LIST_I64 else "PyFloat_FromDouble(v)"
        lines.append("    const out = PyList_New(@intCast(ret_slice.len)) orelse return null;")
        lines.append("    for (ret_slice, 0..) |v, idx| {")
        lines.append(f"        const item = {box_fn} orelse {{ Py_DecRef(out); return null; }};")
        lines.append("        _ = PyList_SetItem(out, @intCast(idx), item);")
        lines.append("    }")
        lines.append("    return out;")
    else:
        raise ValueError(f"codegen unsupported return type {ir.return_type}")

    lines.append("}")
    return "\n".join(lines) + "\n"
