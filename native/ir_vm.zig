//! Compiler-free unboxed typed-IR register VM executed inside `_epona_core.abi3.so`.
//!
//! Executes flat 8-byte instructions lowered from Tier 3 `IRFunction` in <0.2 ms
//! with zero external compiler, zero per-step Python boxing, exact checked i64
//! overflow deoptimization, IEEE-754 f64 + math.* intrinsics, contiguous sequence
//! & fresh-list operations, and bounded self-recursion.

const std = @import("std");
const k = @import("kernels.zig");
const py = k.py;
const Object = k.Object;

extern fn za_is_bytearray_exact(o: Object) c_int;

pub const VmInst = extern struct {
    op: u8,
    dst: u8,
    a: u8,
    b: u8,
    imm: i32,
};

// Parameter & return type tags (must match src/epona/tier3/vm_compiler.py)
pub const TY_NONE: u8 = 0;
pub const TY_I64: u8 = 1;
pub const TY_F64: u8 = 2;
pub const TY_BOOL: u8 = 3;
pub const TY_BYTES: u8 = 4;
pub const TY_BYTEARRAY: u8 = 5;
pub const TY_STR: u8 = 6;
pub const TY_LIST_I64: u8 = 7;
pub const TY_LIST_F64: u8 = 8;
pub const TY_TUPLE_I64: u8 = 9;
pub const TY_TUPLE_F64: u8 = 10;
pub const TY_TUPLE_RET: u8 = 11;
// Heterogeneous 2-tuple parameter: (i64, list[f64]) or (i64, list[i64]) or (i64, tuple[f64])
pub const TY_TUPLE2_I64_LIST_F64: u8 = 12;
pub const TY_TUPLE2_I64_LIST_I64: u8 = 13;
pub const TY_TUPLE2_I64_TUPLE_F64: u8 = 14;

// VM Opcodes (must match src/epona/tier3/vm_compiler.py)
pub const OP_CONST: u8 = 1; // regs[dst] = consts[imm]
pub const OP_LOAD_SLOT: u8 = 2; // regs[dst] = slots[a]
pub const OP_STORE_SLOT: u8 = 3; // slots[dst] = regs[a]
pub const OP_MOV: u8 = 4; // regs[dst] = regs[a]
pub const OP_CAST_I64_F64: u8 = 5;
pub const OP_CAST_F64_I64: u8 = 6;
pub const OP_I64_TO_BOOL: u8 = 7;
pub const OP_F64_TO_BOOL: u8 = 8;
pub const OP_BOOL_NOT: u8 = 9;

// Checked i64 arithmetic
pub const OP_I64_ADD: u8 = 10;
pub const OP_I64_SUB: u8 = 11;
pub const OP_I64_MUL: u8 = 12;
pub const OP_I64_FLOORDIV: u8 = 13;
pub const OP_I64_MOD: u8 = 14;
pub const OP_I64_POW: u8 = 15;
pub const OP_I64_AND: u8 = 16;
pub const OP_I64_OR: u8 = 17;
pub const OP_I64_XOR: u8 = 18;
pub const OP_I64_LSHIFT: u8 = 19;
pub const OP_I64_RSHIFT: u8 = 20;
pub const OP_I64_NEG: u8 = 21;
pub const OP_I64_INVERT: u8 = 22;
pub const OP_I64_ABS: u8 = 23;
pub const OP_I64_MIN: u8 = 24;
pub const OP_I64_MAX: u8 = 25;

// IEEE-754 f64 arithmetic
pub const OP_F64_ADD: u8 = 30;
pub const OP_F64_SUB: u8 = 31;
pub const OP_F64_MUL: u8 = 32;
pub const OP_F64_DIV: u8 = 33;
pub const OP_F64_FLOORDIV: u8 = 34;
pub const OP_F64_MOD: u8 = 35;
pub const OP_F64_POW: u8 = 36;
pub const OP_F64_NEG: u8 = 37;
pub const OP_F64_ABS: u8 = 38;
pub const OP_F64_MIN: u8 = 39;
pub const OP_F64_MAX: u8 = 40;

// Comparisons (imm = cmp_kind: 0=lt,1=le,2=eq,3=ne,4=gt,5=ge)
pub const OP_I64_CMP: u8 = 45;
pub const OP_F64_CMP: u8 = 46;
pub const OP_BOOL_CMP: u8 = 47; // imm: 2=eq, 3=ne
pub const OP_I64_F64_CMP: u8 = 48; // exact Python mixed int-float comparison
pub const OP_F64_I64_CMP: u8 = 49;

// Math intrinsics (imm = math_fn id)
pub const OP_MATH_UNARY: u8 = 50;
pub const OP_MATH_BINARY: u8 = 51;

// Control flow
pub const OP_JMP: u8 = 55; // pc = imm
pub const OP_BR: u8 = 56; // if regs[a] != 0: pc = imm else pc += 1
pub const OP_DEOPT: u8 = 57;
pub const OP_RET: u8 = 58; // return regs[a]
pub const OP_SET_RET_TUP: u8 = 59; // ret_tup[dst] = regs[a]
pub const OP_RET_TUP: u8 = 60;

// Loops & sequences
pub const OP_RANGE_INIT: u8 = 65; // dst=idx_s, a=start_r, b=stop_r, imm=(stop_s | step_s<<8 | step_r<<16)
pub const OP_RANGE_HAS_NEXT: u8 = 66; // dst=cond_r, a=idx_s, b=stop_s, imm=step_s
pub const OP_RANGE_NEXT: u8 = 67; // dst=val_r, a=idx_s, b=step_s
pub const OP_SEQ_HAS_NEXT: u8 = 68; // dst=cond_r, a=idx_s, b=stop_s
pub const OP_SEQ_LEN: u8 = 69; // dst=len_r, a=seq_reg (holds seq handle)
pub const OP_SEQ_GET: u8 = 70; // dst=val_r, a=seq_reg, b=idx_r, imm=kind(0=i64/f64, 1=u8)
pub const OP_SEQ_NEXT: u8 = 71; // dst=val_r, a=idx_s, b=seq_reg, imm=(cond_r | (advance<<8))
pub const OP_SEQ_SUM_I64: u8 = 72; // dst=val_r, a=seq_reg
pub const OP_SEQ_SUM_F64: u8 = 73; // dst=val_r, a=seq_reg
pub const OP_ENUM_NEXT_CNT: u8 = 74; // dst=val_r, a=cnt_s, b=cond_r

pub const OP_RECORD_LENGTH: u8 = 75; // a=sequence, imm=stride
pub const OP_RECORD_FIELD: u8 = 76; // a=sequence, b=byte index, imm=condition | offset<<8 | format<<16

// Fresh local lists
pub const OP_FLIST_NEW: u8 = 80; // dst=fl_id
pub const OP_FLIST_REPEAT: u8 = 81; // dst=fl_id, a=val_r, b=n_r
pub const OP_FLIST_APPEND: u8 = 82; // dst=fl_id, a=val_r
pub const OP_FLIST_ALIAS: u8 = 83; // dst=fl_dst, a=fl_src
pub const OP_FLIST_LEN: u8 = 84; // dst=len_r, a=fl_id
pub const OP_FLIST_GET: u8 = 85; // dst=val_r, a=fl_id, b=idx_r
pub const OP_FLIST_SET: u8 = 86; // dst=fl_id, a=idx_r, b=val_r
pub const OP_FLIST_NEXT: u8 = 87; // dst=val_r, a=idx_s, b=fl_id, imm=cond_r
pub const OP_FLIST_MAT: u8 = 88; // dst=reg, a=fl_id (stores fl_id in reg for return)
pub const OP_FLIST_SUM_I64: u8 = 89; // dst=val_r, a=fl_id
pub const OP_FLIST_SUM_F64: u8 = 90; // dst=val_r, a=fl_id
pub const OP_FLIST_RANGE: u8 = 91; // dst=fl_id, a=start_r, b=stop_r, imm=step_r
pub const OP_FLIST_COPY: u8 = 92; // dst=fl_dst, a=fl_src
pub const OP_FLIST_REV_PREFIX: u8 = 93; // dst=fl_id, a=k_r, b=stop_r
pub const OP_FLIST_POP: u8 = 94; // dst=val_r, a=fl_id, b=idx_r

// Self-recursion
pub const OP_SET_CALL_ARG: u8 = 95; // dst=arg_idx, a=src_r
pub const OP_SELF_CALL: u8 = 96; // dst=ret_r, a=nargs
pub const OP_FLIST_INSERT: u8 = 97; // dst=fl_id, a=idx_r, b=val_r

// Tuple-2 unpack from pre-unboxed parameter slots
pub const OP_UNPACK_TUP2: u8 = 98; // dst=elem0_r, a=elem1_r, b=param_idx

// Math unary ids
const MATH_SQRT: i32 = 0;
const MATH_SIN: i32 = 1;
const MATH_COS: i32 = 2;
const MATH_TAN: i32 = 3;
const MATH_ASIN: i32 = 4;
const MATH_ACOS: i32 = 5;
const MATH_ATAN: i32 = 6;
const MATH_RADIANS: i32 = 7;
const MATH_DEGREES: i32 = 8;
const MATH_EXP: i32 = 9;
const MATH_LOG: i32 = 10;
const MATH_LOG2: i32 = 11;
const MATH_LOG10: i32 = 12;
const MATH_FABS: i32 = 13;
const MATH_FLOOR: i32 = 14;
const MATH_CEIL: i32 = 15;

// Math binary ids
const MATH_ATAN2: i32 = 0;
const MATH_HYPOT: i32 = 1;

pub const VmProgram = extern struct {
    code: [*]const VmInst,
    code_len: u32,
    consts: [*]const u64,
    consts_len: u32,
    param_kinds: [8]u8,
    param_slots: [8]u8,
    nparams: u8,
    nslots: u8,
    nregs: u8,
    nfresh: u8,
    fresh_kinds: [16]u8,
    ret_kind: u8,
    ret_tuple_len: u8,
    ret_tuple_kinds: [8]u8,
    stream_inputs: u8,
    is_recursive: u8,
    can_release_gil: u8,
    shared_slots: u8,
    entry_pc: u32,
};

const SeqKind = enum(u8) {
    empty = 0,
    bytes_u8 = 1,
    buf_u64 = 2,
    stream_list_i64 = 3,
    stream_list_f64 = 4,
    stream_tuple_i64 = 5,
    stream_tuple_f64 = 6,
};

const SeqBuf = struct {
    kind: SeqKind = .empty,
    len: usize = 0,
    ptr_u8: [*]const u8 = undefined,
    ptr_u64: [*]const u64 = undefined,
    py_obj: Object = null,
    heap_u64: ?[]u64 = null,
};

const MAX_REGS = 256;
const MAX_SLOTS = 64;
const MAX_SEQS = 16;
const MAX_FRESH = 16;

inline fn asI64(w: u64) i64 {
    return @bitCast(w);
}
inline fn fromI64(v: i64) u64 {
    return @bitCast(v);
}
inline fn asF64(w: u64) f64 {
    return @bitCast(w);
}
inline fn fromF64(v: f64) u64 {
    return @bitCast(v);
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

inline fn pyI64Pow(base_in: i64, exp_in: i64) ?i64 {
    if (exp_in < 0) return null;
    if (exp_in == 0) return 1;
    var base = base_in;
    var exp: u64 = @intCast(exp_in);
    var result: i64 = 1;
    while (exp > 0) {
        if ((exp & 1) != 0) {
            const ov = @mulWithOverflow(result, base);
            if (ov[1] != 0) return null;
            result = ov[0];
        }
        exp >>= 1;
        if (exp > 0) {
            const ov = @mulWithOverflow(base, base);
            if (ov[1] != 0) return null;
            base = ov[0];
        }
    }
    return result;
}

inline fn pyF64FloorDiv(a: f64, b: f64) ?f64 {
    if (b == 0.0) return null;
    const mod = @rem(a, b);
    var div = (a - mod) / b;
    if (mod != 0.0 and ((b < 0.0) != (mod < 0.0))) div -= 1.0;
    // CPython _float_div_mod and the generated backend restore the sign
    // directly. Adding a negative zero to a positive zero loses its sign.
    if (div == 0.0) return std.math.copysign(@as(f64, 0.0), a / b);
    const floored = @floor(div);
    return if (div - floored > 0.5) floored + 1.0 else floored;
}

inline fn pyF64Mod(a: f64, b: f64) ?f64 {
    if (b == 0.0) return null;
    var mod = @rem(a, b);
    if (mod != 0.0) {
        if ((b < 0.0) != (mod < 0.0)) mod += b;
    } else {
        mod = std.math.copysign(@as(f64, 0.0), b);
    }
    return mod;
}

inline fn pyCmpI64F64(a: i64, b: f64) ?std.math.Order {
    if (std.math.isNan(b)) return null;
    if (std.math.isInf(b)) return if (b > 0.0) .lt else .gt;
    if (b < -9223372036854775808.0) return .gt;
    if (b >= 9223372036854775808.0) return .lt;
    const bf = @floor(b);
    const bi: i64 = @intFromFloat(bf);
    if (a < bi) return .lt;
    if (a > bi) return .gt;
    if (b > bf) return .lt;
    return .eq;
}

inline fn pyIndex(idx: i64, len: usize) ?usize {
    var i = idx;
    const slen: i64 = @intCast(len);
    if (i < 0) i += slen;
    if (i < 0 or i >= slen) return null;
    return @intCast(i);
}

inline fn cmpOrder(ord_opt: ?std.math.Order, cmp_kind: i32) u64 {
    if (ord_opt) |ord| {
        const res = switch (cmp_kind) {
            0 => ord == .lt,
            1 => ord != .gt,
            2 => ord == .eq,
            3 => ord != .eq,
            4 => ord == .gt,
            5 => ord != .lt,
            else => false,
        };
        return if (res) 1 else 0;
    }
    return if (cmp_kind == 3) 1 else 0;
}

// Numeric fields have no alignment requirement. Bounds checks also apply
// to capsules supplied directly to the low-level VM constructor.
inline fn recordField(seq: *const SeqBuf, index: u64, operand: i32) ?u64 {
    if (seq.kind != .bytes_u8 or index >= seq.len) return null;
    const offset: usize = @intCast((operand >> 8) & 255);
    if (offset >= seq.len - index) return null;
    const start = @as(usize, @intCast(index)) + offset;
    const data = seq.ptr_u8[start..seq.len];
    const format = (operand >> 16) & 255;
    const endian: std.builtin.Endian = if (operand & (1 << 24) == 0) .little else .big;
    return switch (format) {
        'B' => data[0],
        'b' => fromI64(@as(i8, @bitCast(data[0]))),
        'H' => if (data.len >= 2) std.mem.readInt(u16, data[0..2], endian) else null,
        'h' => if (data.len >= 2) fromI64(std.mem.readInt(i16, data[0..2], endian)) else null,
        'I' => if (data.len >= 4) std.mem.readInt(u32, data[0..4], endian) else null,
        'i' => if (data.len >= 4) fromI64(std.mem.readInt(i32, data[0..4], endian)) else null,
        'f' => if (data.len >= 4) fromF64(@as(f32, @bitCast(std.mem.readInt(u32, data[0..4], endian)))) else null,
        'd' => if (data.len >= 8) std.mem.readInt(u64, data[0..8], endian) else null,
        else => null,
    };
}

inline fn seqLoadElem(seq: *const SeqBuf, idx: usize) ?u64 {
    switch (seq.kind) {
        .bytes_u8 => return @as(u64, seq.ptr_u8[idx]),
        .buf_u64 => return seq.ptr_u64[idx],
        .stream_list_i64 => {
            const it = k.za_list_get_borrowed(seq.py_obj, @intCast(idx));
            if (it == null) return null;
            const v = k.extractExactI64(it) orelse return null;
            return fromI64(v);
        },
        .stream_list_f64 => {
            const it = k.za_list_get_borrowed(seq.py_obj, @intCast(idx));
            if (it == null) return null;
            const v = k.extractExactF64(it) orelse return null;
            return fromF64(v);
        },
        .stream_tuple_i64 => {
            const it = k.za_tuple_get_borrowed(seq.py_obj, @intCast(idx));
            if (it == null) return null;
            const v = k.extractExactI64(it) orelse return null;
            return fromI64(v);
        },
        .stream_tuple_f64 => {
            const it = k.za_tuple_get_borrowed(seq.py_obj, @intCast(idx));
            if (it == null) return null;
            const v = k.extractExactF64(it) orelse return null;
            return fromF64(v);
        },
        .empty => return null,
    }
}

fn unboxSeq(
    obj: Object,
    kind: u8,
    stream: bool,
    stk_buf: []u64,
    alloc: std.mem.Allocator,
    out_seq: *SeqBuf,
) bool {
    switch (kind) {
        TY_BYTES => {
            if (k.za_is_bytes_exact(obj) == 0) return false;
            var ptr: [*c]u8 = null;
            var len: py.Py_ssize_t = 0;
            if (py.PyBytes_AsStringAndSize(obj, &ptr, &len) < 0) {
                py.PyErr_Clear();
                return false;
            }
            out_seq.* = .{ .kind = .bytes_u8, .len = @intCast(len), .ptr_u8 = @ptrCast(ptr) };
            return true;
        },
        TY_BYTEARRAY => {
            if (za_is_bytearray_exact(obj) == 0) return false;
            const len: usize = @intCast(py.PyByteArray_Size(obj));
            const ptr = py.PyByteArray_AsString(obj);
            out_seq.* = .{ .kind = .bytes_u8, .len = len, .ptr_u8 = @ptrCast(ptr) };
            return true;
        },
        TY_STR => {
            if (k.za_is_unicode_exact(obj) == 0) return false;
            var len: py.Py_ssize_t = 0;
            const ptr = py.PyUnicode_AsUTF8AndSize(obj, &len);
            if (ptr == null) {
                py.PyErr_Clear();
                return false;
            }
            const ulen: usize = @intCast(len);
            const slice: [*]const u8 = @ptrCast(ptr);
            // Require ASCII for byte-indexed codepoint parity
            var i: usize = 0;
            while (i < ulen) : (i += 1) {
                if (slice[i] >= 128) return false;
            }
            out_seq.* = .{ .kind = .bytes_u8, .len = ulen, .ptr_u8 = slice };
            return true;
        },
        TY_LIST_I64, TY_LIST_F64, TY_TUPLE_I64, TY_TUPLE_F64 => {
            const is_list = (kind == TY_LIST_I64 or kind == TY_LIST_F64);
            const is_i64 = (kind == TY_LIST_I64 or kind == TY_TUPLE_I64);
            if (is_list) {
                if (k.za_is_list_exact(obj) == 0) return false;
            } else {
                if (k.za_is_tuple_exact(obj) == 0) return false;
            }
            const n: usize = @intCast(if (is_list) py.PyList_Size(obj) else py.PyTuple_Size(obj));
            if (stream) {
                const sk: SeqKind = if (is_list)
                    (if (is_i64) .stream_list_i64 else .stream_list_f64)
                else
                    (if (is_i64) .stream_tuple_i64 else .stream_tuple_f64);
                out_seq.* = .{ .kind = sk, .len = n, .py_obj = obj };
                return true;
            }
            var dst: []u64 = undefined;
            var heap: ?[]u64 = null;
            if (n <= stk_buf.len) {
                dst = stk_buf[0..n];
            } else {
                heap = alloc.alloc(u64, n) catch return false;
                dst = heap.?;
            }
            var i: usize = 0;
            while (i < n) : (i += 1) {
                const item = if (is_list) k.za_list_get_borrowed(obj, @intCast(i)) else k.za_tuple_get_borrowed(obj, @intCast(i));
                if (item == null) {
                    if (heap) |h| alloc.free(h);
                    return false;
                }
                if (is_i64) {
                    const v = k.extractExactI64(item) orelse {
                        if (heap) |h| alloc.free(h);
                        return false;
                    };
                    dst[i] = fromI64(v);
                } else {
                    const v = k.extractExactF64(item) orelse {
                        if (heap) |h| alloc.free(h);
                        return false;
                    };
                    dst[i] = fromF64(v);
                }
            }
            out_seq.* = .{ .kind = .buf_u64, .len = n, .ptr_u64 = dst.ptr, .heap_u64 = heap };
            return true;
        },
        else => return false,
    }
}

fn vmExecFrame(
    comptime R: usize,
    comptime S: usize,
    prog: *const VmProgram,
    init_params: *const [8]u64,
    tup2_elem0: *const [8]u64,
    tup2_elem1: *const [8]u64,
    seqs: *const [MAX_SEQS]SeqBuf,
    fresh: *[MAX_FRESH]std.ArrayListUnmanaged(u64),
    alloc: std.mem.Allocator,
    depth: u32,
    deopt: *bool,
    ret_tup_out: ?[*]u64,
) u64 {
    const max_depth: u32 = if (R <= 32) 400 else 128;
    if (depth > max_depth) {
        deopt.* = true;
        return 0;
    }

    var regs: [R]u64 = undefined;
    if (prog.nregs > 0) {
        @memset(regs[0..prog.nregs], 0);
    }
    var separate_slots: [S]u64 = undefined;
    const slots = if (prog.shared_slots != 0) regs[0..S] else separate_slots[0..S];
    if (prog.shared_slots == 0 and prog.nslots > 0) {
        @memset(separate_slots[0..prog.nslots], 0);
    }
    var call_args: [8]u64 = .{0} ** 8;

    var pi: usize = 0;
    while (pi < prog.nparams) : (pi += 1) {
        slots[prog.param_slots[pi]] = init_params[pi];
    }

    const code = prog.code;
    const consts = prog.consts;
    var pc: usize = prog.entry_pc;
    var inst = code[pc];
    pc += 1;

    sw: switch (inst.op) {
        OP_CONST => {
            regs[inst.dst] = consts[@intCast(inst.imm)];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_LOAD_SLOT => {
            regs[inst.dst] = slots[inst.a];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_STORE_SLOT => {
            slots[inst.dst] = regs[inst.a];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_MOV => {
            regs[inst.dst] = regs[inst.a];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_CAST_I64_F64 => {
            regs[inst.dst] = fromF64(@floatFromInt(asI64(regs[inst.a])));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_CAST_F64_I64 => {
            const v = asF64(regs[inst.a]);
            if (!std.math.isFinite(v) or v < -9.2233720368547758e18 or v >= 9.2233720368547758e18) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(@intFromFloat(@trunc(v)));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_TO_BOOL => {
            regs[inst.dst] = if (asI64(regs[inst.a]) != 0) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_TO_BOOL => {
            regs[inst.dst] = if (asF64(regs[inst.a]) != 0.0) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_BOOL_NOT => {
            regs[inst.dst] = if (regs[inst.a] == 0) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // i64 arithmetic
        OP_I64_ADD => {
            const ov = @addWithOverflow(asI64(regs[inst.a]), asI64(regs[inst.b]));
            if (ov[1] != 0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(ov[0]);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_SUB => {
            const ov = @subWithOverflow(asI64(regs[inst.a]), asI64(regs[inst.b]));
            if (ov[1] != 0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(ov[0]);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_MUL => {
            const ov = @mulWithOverflow(asI64(regs[inst.a]), asI64(regs[inst.b]));
            if (ov[1] != 0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(ov[0]);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_FLOORDIV => {
            const r = pyFloorDiv(asI64(regs[inst.a]), asI64(regs[inst.b])) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fromI64(r);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_MOD => {
            const r = pyMod(asI64(regs[inst.a]), asI64(regs[inst.b])) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fromI64(r);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_POW => {
            const r = pyI64Pow(asI64(regs[inst.a]), asI64(regs[inst.b])) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fromI64(r);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_AND => {
            regs[inst.dst] = fromI64(asI64(regs[inst.a]) & asI64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_OR => {
            regs[inst.dst] = fromI64(asI64(regs[inst.a]) | asI64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_XOR => {
            regs[inst.dst] = fromI64(asI64(regs[inst.a]) ^ asI64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_LSHIFT => {
            const lhs = asI64(regs[inst.a]);
            const rhs = asI64(regs[inst.b]);
            if (rhs < 0 or rhs >= 63) {
                deopt.* = true;
                return 0;
            }
            const sh: u6 = @intCast(rhs);
            const res = lhs << sh;
            if ((res >> sh) != lhs) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(res);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_RSHIFT => {
            const lhs = asI64(regs[inst.a]);
            const rhs = asI64(regs[inst.b]);
            if (rhs < 0) {
                deopt.* = true;
                return 0;
            }
            const res: i64 = if (rhs >= 63) (if (lhs < 0) -1 else 0) else (lhs >> @intCast(rhs));
            regs[inst.dst] = fromI64(res);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_NEG => {
            const v = asI64(regs[inst.a]);
            if (v == std.math.minInt(i64)) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(-v);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_INVERT => {
            regs[inst.dst] = fromI64(~asI64(regs[inst.a]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_ABS => {
            const v = asI64(regs[inst.a]);
            if (v == std.math.minInt(i64)) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromI64(if (v < 0) -v else v);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_MIN => {
            regs[inst.dst] = fromI64(@min(asI64(regs[inst.a]), asI64(regs[inst.b])));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_MAX => {
            regs[inst.dst] = fromI64(@max(asI64(regs[inst.a]), asI64(regs[inst.b])));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // f64 arithmetic
        OP_F64_ADD => {
            regs[inst.dst] = fromF64(asF64(regs[inst.a]) + asF64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_SUB => {
            regs[inst.dst] = fromF64(asF64(regs[inst.a]) - asF64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_MUL => {
            regs[inst.dst] = fromF64(asF64(regs[inst.a]) * asF64(regs[inst.b]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_DIV => {
            const b = asF64(regs[inst.b]);
            if (b == 0.0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromF64(asF64(regs[inst.a]) / b);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_FLOORDIV => {
            const r = pyF64FloorDiv(asF64(regs[inst.a]), asF64(regs[inst.b])) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fromF64(r);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_MOD => {
            const r = pyF64Mod(asF64(regs[inst.a]), asF64(regs[inst.b])) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fromF64(r);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_POW => {
            const a = asF64(regs[inst.a]);
            const b = asF64(regs[inst.b]);
            if (a < 0.0 and @floor(b) != b) {
                deopt.* = true;
                return 0;
            }
            if (a == 0.0 and b < 0.0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = fromF64(std.math.pow(f64, a, b));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_NEG => {
            regs[inst.dst] = fromF64(-asF64(regs[inst.a]));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_ABS => {
            regs[inst.dst] = fromF64(@abs(asF64(regs[inst.a])));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_MIN => {
            const a = asF64(regs[inst.a]);
            const b = asF64(regs[inst.b]);
            regs[inst.dst] = fromF64(if (b < a) b else a);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_MAX => {
            const a = asF64(regs[inst.a]);
            const b = asF64(regs[inst.b]);
            regs[inst.dst] = fromF64(if (b > a) b else a);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Comparisons
        OP_I64_CMP => {
            const a = asI64(regs[inst.a]);
            const b = asI64(regs[inst.b]);
            const res = switch (inst.imm) {
                0 => a < b,
                1 => a <= b,
                2 => a == b,
                3 => a != b,
                4 => a > b,
                5 => a >= b,
                else => false,
            };
            regs[inst.dst] = if (res) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_CMP => {
            const a = asF64(regs[inst.a]);
            const b = asF64(regs[inst.b]);
            const res = switch (inst.imm) {
                0 => a < b,
                1 => a <= b,
                2 => a == b,
                3 => a != b,
                4 => a > b,
                5 => a >= b,
                else => false,
            };
            regs[inst.dst] = if (res) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_BOOL_CMP => {
            const a = regs[inst.a] != 0;
            const b = regs[inst.b] != 0;
            const res = if (inst.imm == 2) (a == b) else (a != b);
            regs[inst.dst] = if (res) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_I64_F64_CMP => {
            regs[inst.dst] = cmpOrder(pyCmpI64F64(asI64(regs[inst.a]), asF64(regs[inst.b])), inst.imm);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_F64_I64_CMP => {
            const flipped: i32 = switch (inst.imm) {
                0 => 4,
                1 => 5,
                2 => 2,
                3 => 3,
                4 => 0,
                5 => 1,
                else => 2,
            };
            regs[inst.dst] = cmpOrder(pyCmpI64F64(asI64(regs[inst.b]), asF64(regs[inst.a])), flipped);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Math intrinsics
        OP_MATH_UNARY => {
            const x = asF64(regs[inst.a]);
            switch (inst.imm) {
                MATH_SQRT => {
                    if (x < 0.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(@sqrt(x));
                },
                MATH_SIN => regs[inst.dst] = fromF64(@sin(x)),
                MATH_COS => regs[inst.dst] = fromF64(@cos(x)),
                MATH_TAN => regs[inst.dst] = fromF64(@tan(x)),
                MATH_ASIN => {
                    if (x < -1.0 or x > 1.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(std.math.asin(x));
                },
                MATH_ACOS => {
                    if (x < -1.0 or x > 1.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(std.math.acos(x));
                },
                MATH_ATAN => regs[inst.dst] = fromF64(std.math.atan(x)),
                MATH_RADIANS => regs[inst.dst] = fromF64(x * (std.math.pi / 180.0)),
                MATH_DEGREES => regs[inst.dst] = fromF64(x * (180.0 / std.math.pi)),
                MATH_EXP => {
                    const r = @exp(x);
                    if (std.math.isInf(r) and !std.math.isInf(x)) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(r);
                },
                MATH_LOG => {
                    if (x <= 0.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(@log(x));
                },
                MATH_LOG2 => {
                    if (x <= 0.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(@log2(x));
                },
                MATH_LOG10 => {
                    if (x <= 0.0) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromF64(@log10(x));
                },
                MATH_FABS => regs[inst.dst] = fromF64(@abs(x)),
                MATH_FLOOR => {
                    if (!std.math.isFinite(x)) { deopt.* = true; return 0; }
                    const fl = @floor(x);
                    if (fl < -9.2233720368547758e18 or fl >= 9.2233720368547758e18) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromI64(@intFromFloat(fl));
                },
                MATH_CEIL => {
                    if (!std.math.isFinite(x)) { deopt.* = true; return 0; }
                    const ce = @ceil(x);
                    if (ce < -9.2233720368547758e18 or ce >= 9.2233720368547758e18) { deopt.* = true; return 0; }
                    regs[inst.dst] = fromI64(@intFromFloat(ce));
                },
                else => { deopt.* = true; return 0; },
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_MATH_BINARY => {
            const x = asF64(regs[inst.a]);
            const y = asF64(regs[inst.b]);
            switch (inst.imm) {
                MATH_ATAN2 => regs[inst.dst] = fromF64(std.math.atan2(x, y)),
                MATH_HYPOT => regs[inst.dst] = fromF64(std.math.hypot(x, y)),
                else => { deopt.* = true; return 0; },
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Control flow
        OP_JMP => {
            pc = @intCast(inst.imm);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_BR => {
            if (regs[inst.a] != 0) {
                pc = @intCast(inst.imm);
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_DEOPT => {
            deopt.* = true;
            return 0;
        },
        OP_RET => {
            return regs[inst.a];
        },
        OP_SET_RET_TUP => {
            if (ret_tup_out) |rt| rt[inst.dst] = regs[inst.a];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_RET_TUP => {
            return 0;
        },

        // Range & sequence loops
        OP_RANGE_INIT => {
            const stop_s: usize = @intCast(inst.imm & 0xFF);
            const step_s: usize = @intCast((inst.imm >> 8) & 0xFF);
            const step_r: usize = @intCast((inst.imm >> 16) & 0xFF);
            const step_v = asI64(regs[step_r]);
            if (step_v == 0) {
                deopt.* = true;
                return 0;
            }
            slots[inst.dst] = regs[inst.a];
            slots[stop_s] = regs[inst.b];
            slots[step_s] = fromI64(step_v);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_RANGE_HAS_NEXT => {
            const idx_v = asI64(slots[inst.a]);
            const stop_v = asI64(slots[inst.b]);
            const step_v = asI64(slots[@intCast(inst.imm)]);
            const cond = if (step_v > 0) (idx_v < stop_v) else (idx_v > stop_v);
            regs[inst.dst] = if (cond) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_RANGE_NEXT => {
            const idx_v = asI64(slots[inst.a]);
            const step_v = asI64(slots[inst.b]);
            regs[inst.dst] = fromI64(idx_v);
            const ov = @addWithOverflow(idx_v, step_v);
            if (ov[1] != 0) {
                slots[inst.a] = fromI64(if (step_v > 0) std.math.maxInt(i64) else std.math.minInt(i64));
            } else {
                slots[inst.a] = fromI64(ov[0]);
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_HAS_NEXT => {
            regs[inst.dst] = if (asI64(slots[inst.a]) < asI64(slots[inst.b])) 1 else 0;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_RECORD_LENGTH => {
            if (regs[inst.a] >= MAX_SEQS or inst.imm <= 0) {
                deopt.* = true;
                return 0;
            }
            const seq = &seqs[@intCast(regs[inst.a])];
            if (seq.kind != .bytes_u8 or seq.len == 0 or seq.len % @as(usize, @intCast(inst.imm)) != 0) {
                deopt.* = true;
                return 0;
            }
            regs[inst.dst] = seq.len;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_RECORD_FIELD => {
            if (regs[@intCast(inst.imm & 255)] != 0) {
                if (regs[inst.a] >= MAX_SEQS) {
                    deopt.* = true;
                    return 0;
                }
                regs[inst.dst] = recordField(&seqs[@intCast(regs[inst.a])], regs[inst.b], inst.imm) orelse {
                    deopt.* = true;
                    return 0;
                };
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_LEN => {
            if (regs[inst.a] >= MAX_SEQS) {
                deopt.* = true;
                return 0;
            }
            const sid: usize = @intCast(regs[inst.a]);
            regs[inst.dst] = fromI64(@intCast(seqs[sid].len));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_GET => {
            if (regs[inst.a] >= MAX_SEQS) {
                deopt.* = true;
                return 0;
            }
            const sid: usize = @intCast(regs[inst.a]);
            const seq = &seqs[sid];
            const ui = pyIndex(asI64(regs[inst.b]), seq.len) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = seqLoadElem(seq, ui) orelse {
                deopt.* = true;
                return 0;
            };
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_NEXT => {
            const cond_r: usize = @intCast(inst.imm & 0xFF);
            const advance = ((inst.imm >> 8) & 1) != 0;
            if (regs[cond_r] != 0) {
                if (regs[inst.b] >= MAX_SEQS) {
                    deopt.* = true;
                    return 0;
                }
                const sid: usize = @intCast(regs[inst.b]);
                const idx_i = asI64(slots[inst.a]);
                if (idx_i < 0) {
                    deopt.* = true;
                    return 0;
                }
                const idx: usize = @intCast(idx_i);
                if (idx >= seqs[sid].len) {
                    deopt.* = true;
                    return 0;
                }
                regs[inst.dst] = seqLoadElem(&seqs[sid], idx) orelse {
                    deopt.* = true;
                    return 0;
                };
                if (advance) {
                    slots[inst.a] = fromI64(idx_i + 1);
                }
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_SUM_I64 => {
            if (regs[inst.a] >= MAX_SEQS) {
                deopt.* = true;
                return 0;
            }
            const sid: usize = @intCast(regs[inst.a]);
            const seq = &seqs[sid];
            var acc: i128 = 0;
            var i: usize = 0;
            while (i < seq.len) : (i += 1) {
                const w = seqLoadElem(seq, i) orelse { deopt.* = true; return 0; };
                acc += @as(i128, asI64(w));
            }
            if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) { deopt.* = true; return 0; }
            regs[inst.dst] = fromI64(@intCast(acc));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SEQ_SUM_F64 => {
            if (regs[inst.a] >= MAX_SEQS) {
                deopt.* = true;
                return 0;
            }
            const sid: usize = @intCast(regs[inst.a]);
            const seq = &seqs[sid];
            var acc: f64 = 0.0;
            var i: usize = 0;
            while (i < seq.len) : (i += 1) {
                const w = seqLoadElem(seq, i) orelse { deopt.* = true; return 0; };
                acc += asF64(w);
            }
            regs[inst.dst] = fromF64(acc);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_ENUM_NEXT_CNT => {
            if (regs[inst.b] != 0) {
                const cur = asI64(slots[inst.a]);
                regs[inst.dst] = fromI64(cur);
                slots[inst.a] = fromI64(cur + 1);
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Fresh local lists
        OP_FLIST_NEW => {
            fresh[inst.dst].clearRetainingCapacity();
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_REPEAT => {
            const cnt_i = asI64(regs[inst.b]);
            const cnt: usize = if (cnt_i <= 0) 0 else @intCast(cnt_i);
            fresh[inst.dst].clearRetainingCapacity();
            fresh[inst.dst].appendNTimes(alloc, regs[inst.a], cnt) catch { deopt.* = true; return 0; };
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_APPEND => {
            fresh[inst.dst].append(alloc, regs[inst.a]) catch { deopt.* = true; return 0; };
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_ALIAS => {
            if (inst.dst != inst.a) {
                const old = fresh[inst.dst];
                fresh[inst.dst] = fresh[inst.a];
                fresh[inst.a] = old;
                fresh[inst.a].clearRetainingCapacity();
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_LEN => {
            regs[inst.dst] = fromI64(@intCast(fresh[inst.a].items.len));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_GET => {
            const items = fresh[inst.a].items;
            const ui = pyIndex(asI64(regs[inst.b]), items.len) orelse { deopt.* = true; return 0; };
            regs[inst.dst] = items[ui];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_SET => {
            const items = fresh[inst.dst].items;
            const ui = pyIndex(asI64(regs[inst.a]), items.len) orelse { deopt.* = true; return 0; };
            items[ui] = regs[inst.b];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_NEXT => {
            if (regs[@intCast(inst.imm)] != 0) {
                const idx_i = asI64(slots[inst.a]);
                const items = fresh[inst.b].items;
                if (idx_i < 0) {
                    deopt.* = true;
                    return 0;
                }
                const idx: usize = @intCast(idx_i);
                if (idx >= items.len) {
                    deopt.* = true;
                    return 0;
                }
                regs[inst.dst] = items[idx];
                slots[inst.a] = fromI64(idx_i + 1);
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_MAT => {
            regs[inst.dst] = inst.a;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_SUM_I64 => {
            var acc: i128 = 0;
            for (fresh[inst.a].items) |w| acc += @as(i128, asI64(w));
            if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) { deopt.* = true; return 0; }
            regs[inst.dst] = fromI64(@intCast(acc));
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_SUM_F64 => {
            var acc: f64 = 0.0;
            for (fresh[inst.a].items) |w| acc += asF64(w);
            regs[inst.dst] = fromF64(acc);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_RANGE => {
            const start_v = asI64(regs[inst.a]);
            const stop_v = asI64(regs[inst.b]);
            const step_v = asI64(regs[@intCast(inst.imm)]);
            if (step_v == 0) {
                deopt.* = true;
                return 0;
            }
            var cnt: usize = 0;
            if (step_v > 0 and start_v < stop_v) {
                const diff: i128 = @as(i128, stop_v) - @as(i128, start_v);
                const c128 = @divFloor(diff - 1, @as(i128, step_v)) + 1;
                if (c128 > 10_000_000) {
                    deopt.* = true;
                    return 0;
                }
                cnt = @intCast(c128);
            } else if (step_v < 0 and start_v > stop_v) {
                const diff: i128 = @as(i128, start_v) - @as(i128, stop_v);
                const c128 = @divFloor(diff - 1, -@as(i128, step_v)) + 1;
                if (c128 > 10_000_000) {
                    deopt.* = true;
                    return 0;
                }
                cnt = @intCast(c128);
            }
            fresh[inst.dst].clearRetainingCapacity();
            fresh[inst.dst].ensureTotalCapacity(alloc, cnt) catch {
                deopt.* = true;
                return 0;
            };
            fresh[inst.dst].items.len = cnt;
            var cur = start_v;
            var idx: usize = 0;
            while (idx < cnt) : (idx += 1) {
                fresh[inst.dst].items[idx] = fromI64(cur);
                cur +%= step_v;
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_COPY => {
            if (inst.dst != inst.a) {
                const src_items = fresh[inst.a].items;
                fresh[inst.dst].clearRetainingCapacity();
                fresh[inst.dst].appendSlice(alloc, src_items) catch {
                    deopt.* = true;
                    return 0;
                };
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_REV_PREFIX => {
            const k_v = asI64(regs[inst.a]);
            const stop_v = asI64(regs[inst.b]);
            const items = fresh[inst.dst].items;
            if (k_v < 0 or stop_v != k_v + 1 or @as(usize, @intCast(stop_v)) > items.len) {
                deopt.* = true;
                return 0;
            }
            var lo: usize = 0;
            var hi: usize = @intCast(k_v);
            while (lo < hi) {
                const tmp = items[lo];
                items[lo] = items[hi];
                items[hi] = tmp;
                lo += 1;
                hi -= 1;
            }
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_POP => {
            const ui = pyIndex(asI64(regs[inst.b]), fresh[inst.a].items.len) orelse {
                deopt.* = true;
                return 0;
            };
            regs[inst.dst] = fresh[inst.a].orderedRemove(ui);
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_FLIST_INSERT => {
            const len_i: i64 = @intCast(fresh[inst.dst].items.len);
            var pos_i = asI64(regs[inst.a]);
            if (pos_i < 0) {
                pos_i += len_i;
                if (pos_i < 0) pos_i = 0;
            } else if (pos_i > len_i) {
                pos_i = len_i;
            }
            fresh[inst.dst].insert(alloc, @intCast(pos_i), regs[inst.b]) catch {
                deopt.* = true;
                return 0;
            };
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Self-recursion
        OP_SET_CALL_ARG => {
            call_args[inst.dst] = regs[inst.a];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },
        OP_SELF_CALL => {
            const sub = vmExecFrame(R, S, prog, &call_args, tup2_elem0, tup2_elem1, seqs, fresh, alloc, depth + 1, deopt, null);
            if (deopt.*) return 0;
            regs[inst.dst] = sub;
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        // Heterogeneous 2-tuple parameter unpack
        OP_UNPACK_TUP2 => {
            regs[inst.dst] = tup2_elem0[inst.b];
            regs[inst.a] = tup2_elem1[inst.b];
            inst = code[pc];
            pc += 1;
            continue :sw inst.op;
        },

        else => {
            deopt.* = true;
            return 0;
        },
    }
}

// The core verifier limits this entry to straight-line scalar operations.
// No Python allocations, callbacks or GIL release before publishing the snapshot.
pub export fn za_vm_prefix(ctx: *const anyopaque, inputs: *const [8]u64, out: [*]u64) callconv(.C) c_int {
    const prog: *const VmProgram = @ptrCast(@alignCast(ctx));
    const unused: [8]u64 = @splat(0);
    const seqs: [MAX_SEQS]SeqBuf = undefined;
    var fresh: [MAX_FRESH]std.ArrayListUnmanaged(u64) = undefined;
    var failed = false;
    _ = vmExecFrame(MAX_REGS, MAX_SLOTS, prog, inputs, &unused, &unused, &seqs, &fresh,
        std.heap.c_allocator, 0, &failed, out);
    return @intFromBool(!failed);
}

/// Direct C-ABI `ZaCtxNativeFn` entrypoint invoked by `_epona_hook` PIC dispatch.
pub export fn za_vm_exec(
    ctx: *const anyopaque,
    args: [*]const Object,
    nargs: py.Py_ssize_t,
    _: Object,
    guard_failed: *c_int,
) callconv(.C) Object {
    guard_failed.* = 0;
    const prog: *const VmProgram = @ptrCast(@alignCast(ctx));
    if (nargs != @as(py.Py_ssize_t, prog.nparams)) {
        guard_failed.* = 1;
        return null;
    }

    const alloc = std.heap.c_allocator;
    var init_params: [8]u64 = .{0} ** 8;
    var tup2_elem0: [8]u64 = .{0} ** 8;
    var tup2_elem1: [8]u64 = .{0} ** 8;
    var seqs: [MAX_SEQS]SeqBuf = .{SeqBuf{}} ** MAX_SEQS;
    var seq_count: usize = 0;
    // Stack scratch buffers for small sequences (avoid malloc on hot small inputs)
    var stk_bufs: [4][512]u64 = undefined;
    var stk_used: usize = 0;

    defer {
        for (0..seq_count) |si| {
            if (seqs[si].heap_u64) |h| alloc.free(h);
        }
    }

    const stream = prog.stream_inputs != 0;
    var pi: usize = 0;
    while (pi < prog.nparams) : (pi += 1) {
        const obj = args[pi];
        const pkind = prog.param_kinds[pi];
        switch (pkind) {
            TY_I64 => {
                const v = k.extractExactI64(obj) orelse {
                    guard_failed.* = 1;
                    return null;
                };
                init_params[pi] = fromI64(v);
            },
            TY_F64 => {
                const v = k.extractExactF64(obj) orelse {
                    guard_failed.* = 1;
                    return null;
                };
                init_params[pi] = fromF64(v);
            },
            TY_BOOL => {
                if (k.za_is_bool(obj) == 0) {
                    guard_failed.* = 1;
                    return null;
                }
                init_params[pi] = if (py.PyObject_IsTrue(obj) != 0) 1 else 0;
            },
            TY_NONE => {
                if (obj != k.za_borrowed_none()) {
                    guard_failed.* = 1;
                    return null;
                }
                init_params[pi] = 0;
            },
            TY_BYTES, TY_BYTEARRAY, TY_STR, TY_LIST_I64, TY_LIST_F64, TY_TUPLE_I64, TY_TUPLE_F64 => {
                if (seq_count >= MAX_SEQS) {
                    guard_failed.* = 1;
                    return null;
                }
                const sbuf: []u64 = if (stk_used < stk_bufs.len) blk: {
                    const b = stk_bufs[stk_used][0..];
                    stk_used += 1;
                    break :blk b;
                } else &.{};
                if (!unboxSeq(obj, pkind, stream, sbuf, alloc, &seqs[seq_count])) {
                    guard_failed.* = 1;
                    return null;
                }
                init_params[pi] = seq_count;
                seq_count += 1;
            },
            TY_TUPLE2_I64_LIST_F64, TY_TUPLE2_I64_LIST_I64, TY_TUPLE2_I64_TUPLE_F64 => {
                if (k.za_is_tuple_exact(obj) == 0 or py.PyTuple_Size(obj) != 2) {
                    guard_failed.* = 1;
                    return null;
                }
                const e0 = k.za_tuple_get_borrowed(obj, 0);
                const e1 = k.za_tuple_get_borrowed(obj, 1);
                if (e0 == null or e1 == null) {
                    guard_failed.* = 1;
                    return null;
                }
                const v0 = k.extractExactI64(e0) orelse {
                    guard_failed.* = 1;
                    return null;
                };
                if (seq_count >= MAX_SEQS) {
                    guard_failed.* = 1;
                    return null;
                }
                const seq_kind: u8 = switch (pkind) {
                    TY_TUPLE2_I64_LIST_F64 => TY_LIST_F64,
                    TY_TUPLE2_I64_LIST_I64 => TY_LIST_I64,
                    else => TY_TUPLE_F64,
                };
                const sbuf: []u64 = if (stk_used < stk_bufs.len) blk: {
                    const b = stk_bufs[stk_used][0..];
                    stk_used += 1;
                    break :blk b;
                } else &.{};
                if (!unboxSeq(e1, seq_kind, stream, sbuf, alloc, &seqs[seq_count])) {
                    guard_failed.* = 1;
                    return null;
                }
                tup2_elem0[pi] = fromI64(v0);
                tup2_elem1[pi] = seq_count;
                init_params[pi] = pi;
                seq_count += 1;
            },
            else => {
                guard_failed.* = 1;
                return null;
            },
        }
    }

    var fresh: [MAX_FRESH]std.ArrayListUnmanaged(u64) = .{std.ArrayListUnmanaged(u64){}} ** MAX_FRESH;
    defer {
        for (0..prog.nfresh) |fi| fresh[fi].deinit(alloc);
    }

    var deopt_flag: bool = false;
    var ret_tup: [8]u64 = .{0} ** 8;
    const ret_val = if (prog.nregs <= 32 and prog.nslots <= 16)
        vmExecFrame(32, 16, prog, &init_params, &tup2_elem0, &tup2_elem1, &seqs, &fresh, alloc, 0, &deopt_flag, &ret_tup)
    else
        vmExecFrame(MAX_REGS, MAX_SLOTS, prog, &init_params, &tup2_elem0, &tup2_elem1, &seqs, &fresh, alloc, 0, &deopt_flag, &ret_tup);
    if (deopt_flag) {
        guard_failed.* = 1;
        return null;
    }

    switch (prog.ret_kind) {
        TY_I64 => return py.PyLong_FromLongLong(@intCast(asI64(ret_val))),
        TY_F64 => return py.PyFloat_FromDouble(asF64(ret_val)),
        TY_BOOL => return k.za_return_bool(if (ret_val != 0) 1 else 0),
        TY_NONE => return k.za_return_none(),
        TY_LIST_I64, TY_LIST_F64 => {
            if (ret_val >= prog.nfresh) {
                guard_failed.* = 1;
                return null;
            }
            const fid: usize = @intCast(ret_val);
            const items = fresh[fid].items;
            const out_list = py.PyList_New(@intCast(items.len));
            if (out_list == null) return null;
            const is_i64 = (prog.ret_kind == TY_LIST_I64);
            for (items, 0..) |w, idx| {
                const it = if (is_i64)
                    py.PyLong_FromLongLong(@intCast(asI64(w)))
                else
                    py.PyFloat_FromDouble(asF64(w));
                if (it == null) {
                    py.Py_DecRef(out_list);
                    return null;
                }
                k.za_list_set_steal(out_list, @intCast(idx), it);
            }
            return out_list;
        },
        TY_TUPLE_RET => {
            const n = prog.ret_tuple_len;
            const tup = py.PyTuple_New(@intCast(n));
            if (tup == null) return null;
            for (0..n) |ti| {
                const w = ret_tup[ti];
                const it = switch (prog.ret_tuple_kinds[ti]) {
                    TY_I64 => py.PyLong_FromLongLong(@intCast(asI64(w))),
                    TY_F64 => py.PyFloat_FromDouble(asF64(w)),
                    TY_BOOL => k.za_return_bool(if (w != 0) 1 else 0),
                    else => k.za_return_none(),
                };
                if (it == null) {
                    py.Py_DecRef(tup);
                    return null;
                }
                k.za_tuple_set_steal(tup, @intCast(ti), it);
            }
            return tup;
        },
        else => {
            guard_failed.* = 1;
            return null;
        },
    }
}

// Invocation-scoped dense sequence map over an already verified row program.
pub export fn za_vm_prepared_map(
    prog: *const VmProgram,
    source: Object,
    reuse: c_int,
) callconv(.C) Object {
    if (prog.nparams != 1 or prog.ret_kind != TY_F64 or prog.nfresh != 0 or
        prog.is_recursive != 0 or prog.stream_inputs != 0) return null;
    const kind: u8 = switch (prog.param_kinds[0]) {
        TY_TUPLE2_I64_LIST_I64 => TY_LIST_I64,
        TY_TUPLE2_I64_LIST_F64 => TY_LIST_F64,
        TY_TUPLE2_I64_TUPLE_F64 => TY_TUPLE_F64,
        else => return null,
    };
    const is_list = kind != TY_TUPLE_F64;
    if ((if (is_list) k.za_is_list_exact(source) else k.za_is_tuple_exact(source)) == 0) return null;
    const size = if (is_list) py.PyList_Size(source) else py.PyTuple_Size(source);
    if (size <= 0 or size > 4096) return null;
    const count: usize = @intCast(size);
    const alloc = std.heap.c_allocator;
    var small: [512]u64 = undefined;
    var seqs: [MAX_SEQS]SeqBuf = @splat(SeqBuf{});
    defer if (seqs[0].heap_u64) |heap| alloc.free(heap);
    if (!unboxSeq(source, kind, false, &small, alloc, &seqs[0])) return null;

    const params: [8]u64 = @splat(0);
    const seq_handles: [8]u64 = @splat(0);
    var index: [8]u64 = @splat(0);
    var fresh: [MAX_FRESH]std.ArrayListUnmanaged(u64) = @splat(.{});
    var output: [4096]u64 = undefined;
    for (output[0..count], 0..) |*value, i| {
        if (reuse == 0 and i != 0) {
            if (seqs[0].heap_u64) |heap| alloc.free(heap);
            seqs[0] = .{};
            if (!unboxSeq(source, kind, false, &small, alloc, &seqs[0])) return null;
        }
        index[0] = i;
        var failed = false;
        value.* = if (prog.nregs <= 32 and prog.nslots <= 16)
            vmExecFrame(32, 16, prog, &params, &index, &seq_handles, &seqs, &fresh, alloc, 0, &failed, null)
        else
            vmExecFrame(MAX_REGS, MAX_SLOTS, prog, &params, &index, &seq_handles, &seqs, &fresh, alloc, 0, &failed, null);
        if (failed) return null;
    }
    // No Python allocation or callback during the batch. In particular no
    // snapshot survives boxing, Python execution, or a subsequent invocation.
    const result = py.PyList_New(size);
    if (result == null) return null;
    for (output[0..count], 0..) |value, i| {
        const item = py.PyFloat_FromDouble(asF64(value));
        if (item == null) {
            py.Py_DecRef(result);
            return null;
        }
        k.za_list_set_steal(result, @intCast(i), item);
    }
    return result;
}
