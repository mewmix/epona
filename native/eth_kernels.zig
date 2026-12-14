const std = @import("std");
const simd = @import("core_simd.zig");
const k = @import("kernels.zig");
const py = k.py;
const Object = k.Object;

extern fn za_is_bytearray_exact(o: Object) c_int;
extern fn za_is_bytes_or_sub(o: Object) c_int;
extern fn za_call_one(callable: Object, arg: Object) Object;
extern fn za_long_to_be32(module: Object, obj: Object, is_signed: c_int, bits: u16, out: [*]u8) c_int;
extern fn za_list_append(list: Object, item: Object) c_int;

// ============================================================================
// 1. Keccak-256 & EIP-55 Address Formatting / Validation (from ape-zig-research)
// ============================================================================

pub fn formatAddress(raw20: *const [20]u8, checksum: bool, out: *[42]u8) void {
    out[0] = '0';
    out[1] = 'x';
    const hex = std.fmt.bytesToHex(raw20.*, .lower);
    @memcpy(out[2..42], &hex);
    if (checksum) {
        var hash: [32]u8 = undefined;
        std.crypto.hash.sha3.Keccak256.hash(out[2..42], &hash, .{});
        for (out[2..42], 0..) |*ch, i| {
            const mask: u8 = if ((i & 1) == 0) 0x80 else 0x08;
            if (ch.* >= 'a' and (hash[i >> 1] & mask) != 0) {
                ch.* -= 32;
            }
        }
    }
}

export fn za_try_keccak256_bytes(module: Object, arg: Object) Object {
    var slice: []const u8 = undefined;
    var view: py.Py_buffer = undefined;
    var has_buf = false;
    defer if (has_buf) k.za_release_buffer(&view);

    if (za_is_bytes_or_sub(arg) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(arg, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        slice = ptr[0..@intCast(sz)];
    } else if (za_is_bytearray_exact(arg) != 0) {
        var ptr: [*]const u8 = undefined;
        var len: usize = 0;
        if (k.za_get_readonly_buffer(arg, &ptr, &len, &view) != 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        has_buf = true;
        slice = ptr[0..len];
    } else {
        return k.za_return_fallback(module);
    }

    var digest: [32]u8 = undefined;
    std.crypto.hash.sha3.Keccak256.hash(slice, &digest, .{});
    return py.PyBytes_FromStringAndSize(&digest, 32);
}

export fn za_try_keccak256_text(module: Object, arg: Object) Object {
    if (k.za_is_unicode_exact(arg) == 0) return k.za_return_fallback(module);
    var sz: py.Py_ssize_t = 0;
    const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
    if (ptr == null) {
        py.PyErr_Clear();
        return k.za_return_fallback(module);
    }
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha3.Keccak256.hash(ptr[0..@intCast(sz)], &digest, .{});
    return py.PyBytes_FromStringAndSize(&digest, 32);
}

export fn za_try_keccak256_hexstr(module: Object, arg: Object) Object {
    if (k.za_is_unicode_exact(arg) == 0) return k.za_return_fallback(module);
    var sz: py.Py_ssize_t = 0;
    const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
    if (ptr == null) {
        py.PyErr_Clear();
        return k.za_return_fallback(module);
    }
    const text = simd.strip0x(ptr[0..@intCast(sz)]);
    if ((text.len & 1) != 0) return k.za_return_fallback(module);
    const out_len = text.len / 2;

    var stack_buf: [1024]u8 = undefined;
    var heap_buf: ?[]u8 = null;
    const raw: []u8 = if (out_len <= stack_buf.len) stack_buf[0..out_len] else blk: {
        heap_buf = std.heap.c_allocator.alloc(u8, out_len) catch return k.za_return_fallback(module);
        break :blk heap_buf.?;
    };
    defer if (heap_buf) |b| std.heap.c_allocator.free(b);

    if (!simd.unhex(text, raw)) return k.za_return_fallback(module);
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha3.Keccak256.hash(raw, &digest, .{});
    return py.PyBytes_FromStringAndSize(&digest, 32);
}

export fn za_try_to_checksum_address(module: Object, arg: Object) Object {
    var raw20: [20]u8 = undefined;
    if (k.za_is_unicode_exact(arg) != 0) {
        var sz: py.Py_ssize_t = 0;
        const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
        if (ptr == null) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        const text = simd.strip0x(ptr[0..@intCast(sz)]);
        if (text.len != 40) return k.za_return_fallback(module);
        if (!simd.unhex(text, &raw20)) return k.za_return_fallback(module);
    } else if (za_is_bytes_or_sub(arg) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(arg, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        if (sz != 20) return k.za_return_fallback(module);
        @memcpy(&raw20, ptr[0..20]);
    } else {
        return k.za_return_fallback(module);
    }

    var out: [42]u8 = undefined;
    formatAddress(&raw20, true, &out);
    return py.PyUnicode_FromStringAndSize(&out, 42);
}

export fn za_try_is_checksum_address(module: Object, arg: Object) Object {
    if (k.za_is_unicode_exact(arg) == 0) return k.za_return_fallback(module);
    var sz: py.Py_ssize_t = 0;
    const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
    if (ptr == null) {
        py.PyErr_Clear();
        return k.za_return_fallback(module);
    }
    if (sz != 42 or ptr[0] != '0' or ptr[1] != 'x') {
        return k.za_return_fallback(module);
    }
    const text = ptr[2..42];
    var raw20: [20]u8 = undefined;
    if (!simd.unhex(text, &raw20)) return k.za_return_fallback(module);
    var expected: [42]u8 = undefined;
    formatAddress(&raw20, true, &expected);
    return k.za_return_bool(if (std.mem.eql(u8, ptr[0..42], &expected)) 1 else 0);
}

// ============================================================================
// 2. Spec-Exact Ethereum RLP Encoder & Decoder
// ============================================================================

const RLP_MAX_DEPTH = 64;
const RLP_MAX_CACHED_LISTS = 256;

inline fn rlpLenOfLen(n: usize) usize {
    if (n <= 0xff) return 1;
    if (n <= 0xffff) return 2;
    if (n <= 0xff_ffff) return 3;
    if (n <= 0xffff_ffff) return 4;
    if (n <= 0xff_ffff_ffff) return 5;
    if (n <= 0xffff_ffff_ffff) return 6;
    if (n <= 0xff_ffff_ffff_ffff) return 7;
    return 8;
}

inline fn rlpWriteLengthPrefix(dst: []u8, pos: *usize, base_short: u8, base_long: u8, len: usize) void {
    if (len <= 55) {
        dst[pos.*] = base_short + @as(u8, @intCast(len));
        pos.* += 1;
        return;
    }
    const ll = rlpLenOfLen(len);
    dst[pos.*] = base_long + @as(u8, @intCast(ll));
    pos.* += 1;
    var i: usize = ll;
    while (i > 0) {
        i -= 1;
        const shift: u6 = @intCast(i * 8);
        dst[pos.*] = @truncate(len >> shift);
        pos.* += 1;
    }
}

fn rlpMeasure(
    obj: Object,
    depth: usize,
    list_payloads: *[RLP_MAX_CACHED_LISTS]usize,
    list_count: *usize,
) ?usize {
    if (depth >= RLP_MAX_DEPTH) return null;
    if (k.za_is_bytes_exact(obj) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(obj, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return null;
        }
        const n: usize = @intCast(sz);
        if (n == 1 and ptr[0] < 0x80) return 1;
        if (n <= 55) return 1 + n;
        return 1 + rlpLenOfLen(n) + n;
    }
    if (za_is_bytearray_exact(obj) != 0) {
        var ptr: [*]const u8 = undefined;
        var n: usize = 0;
        var view: py.Py_buffer = undefined;
        if (k.za_get_readonly_buffer(obj, &ptr, &n, &view) != 0) {
            py.PyErr_Clear();
            return null;
        }
        const first: u8 = if (n == 1) ptr[0] else 0x80;
        k.za_release_buffer(&view);
        if (n == 1 and first < 0x80) return 1;
        if (n <= 55) return 1 + n;
        return 1 + rlpLenOfLen(n) + n;
    }
    const is_list = k.za_is_list_exact(obj) != 0;
    const is_tuple = !is_list and (k.za_is_tuple_exact(obj) != 0);
    if (is_list or is_tuple) {
        if (list_count.* >= RLP_MAX_CACHED_LISTS) return null;
        const my_idx = list_count.*;
        list_count.* += 1;
        const count: usize = @intCast(if (is_list) py.PyList_Size(obj) else py.PyTuple_Size(obj));
        var payload_len: usize = 0;
        for (0..count) |i| {
            const item = if (is_list)
                k.za_list_get_borrowed(obj, @intCast(i))
            else
                k.za_tuple_get_borrowed(obj, @intCast(i));
            const child_len = rlpMeasure(item, depth + 1, list_payloads, list_count) orelse return null;
            payload_len += child_len;
        }
        list_payloads[my_idx] = payload_len;
        if (payload_len <= 55) return 1 + payload_len;
        return 1 + rlpLenOfLen(payload_len) + payload_len;
    }
    return null;
}

fn rlpWrite(
    obj: Object,
    dst: []u8,
    pos: *usize,
    list_payloads: *const [RLP_MAX_CACHED_LISTS]usize,
    list_cursor: *usize,
) bool {
    if (k.za_is_bytes_exact(obj) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(obj, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return false;
        }
        const n: usize = @intCast(sz);
        if (n == 1 and ptr[0] < 0x80) {
            dst[pos.*] = ptr[0];
            pos.* += 1;
            return true;
        }
        rlpWriteLengthPrefix(dst, pos, 0x80, 0xb7, n);
        if (n > 0) {
            @memcpy(dst[pos.* .. pos.* + n], ptr[0..n]);
            pos.* += n;
        }
        return true;
    }
    if (za_is_bytearray_exact(obj) != 0) {
        var ptr: [*]const u8 = undefined;
        var n: usize = 0;
        var view: py.Py_buffer = undefined;
        if (k.za_get_readonly_buffer(obj, &ptr, &n, &view) != 0) {
            py.PyErr_Clear();
            return false;
        }
        defer k.za_release_buffer(&view);
        if (n == 1 and ptr[0] < 0x80) {
            dst[pos.*] = ptr[0];
            pos.* += 1;
            return true;
        }
        rlpWriteLengthPrefix(dst, pos, 0x80, 0xb7, n);
        if (n > 0) {
            @memcpy(dst[pos.* .. pos.* + n], ptr[0..n]);
            pos.* += n;
        }
        return true;
    }
    const is_list = k.za_is_list_exact(obj) != 0;
    const is_tuple = !is_list and (k.za_is_tuple_exact(obj) != 0);
    if (is_list or is_tuple) {
        const payload_len = list_payloads[list_cursor.*];
        list_cursor.* += 1;
        rlpWriteLengthPrefix(dst, pos, 0xc0, 0xf7, payload_len);
        const count: usize = @intCast(if (is_list) py.PyList_Size(obj) else py.PyTuple_Size(obj));
        for (0..count) |i| {
            const item = if (is_list)
                k.za_list_get_borrowed(obj, @intCast(i))
            else
                k.za_tuple_get_borrowed(obj, @intCast(i));
            if (!rlpWrite(item, dst, pos, list_payloads, list_cursor)) return false;
        }
        return true;
    }
    return false;
}

export fn za_try_rlp_encode(module: Object, obj: Object) Object {
    var list_payloads: [RLP_MAX_CACHED_LISTS]usize = undefined;
    var list_count: usize = 0;
    const total = rlpMeasure(obj, 0, &list_payloads, &list_count) orelse return k.za_return_fallback(module);
    const out = py.PyBytes_FromStringAndSize(null, @intCast(total));
    if (out == null) return null;
    const dst = py.PyBytes_AsString(out)[0..total];
    var pos: usize = 0;
    var cursor: usize = 0;
    if (!rlpWrite(obj, dst, &pos, &list_payloads, &cursor) or pos != total) {
        py.Py_DecRef(out);
        return k.za_return_fallback(module);
    }
    return out;
}

const RlpDecodeErr = error{ Fallback, PyErr };

fn rlpReadBeLen(data: []const u8, pos: *usize, len_len: usize, strict: bool) RlpDecodeErr!usize {
    if (len_len == 0 or len_len > 8 or len_len > data.len - pos.*) return error.Fallback;
    if (strict and data[pos.*] == 0) return error.Fallback;
    var val: usize = 0;
    for (0..len_len) |i| {
        val = (val << 8) | data[pos.* + i];
    }
    pos.* += len_len;
    if (strict and val < 56) return error.Fallback;
    return val;
}

fn rlpDecodeItem(data: []const u8, pos: *usize, strict: bool, depth: usize) RlpDecodeErr!Object {
    if (depth >= RLP_MAX_DEPTH or pos.* >= data.len) return error.Fallback;
    const b = data[pos.*];
    pos.* += 1;

    if (b < 0x80) {
        const res = py.PyBytes_FromStringAndSize(data[pos.* - 1 ..].ptr, 1);
        if (res == null) return error.PyErr;
        return res;
    }
    if (b <= 0xb7) {
        const n: usize = b - 0x80;
        if (n > data.len - pos.*) return error.Fallback;
        if (strict and n == 1 and data[pos.*] < 0x80) return error.Fallback;
        const start = pos.*;
        pos.* += n;
        const res = py.PyBytes_FromStringAndSize(data[start..].ptr, @intCast(n));
        if (res == null) return error.PyErr;
        return res;
    }
    if (b <= 0xbf) {
        const ll: usize = b - 0xb7;
        const n = try rlpReadBeLen(data, pos, ll, strict);
        if (n > data.len - pos.*) return error.Fallback;
        const start = pos.*;
        pos.* += n;
        const res = py.PyBytes_FromStringAndSize(data[start..].ptr, @intCast(n));
        if (res == null) return error.PyErr;
        return res;
    }

    const payload_len: usize = if (b <= 0xf7)
        @as(usize, b - 0xc0)
    else
        try rlpReadBeLen(data, pos, b - 0xf7, strict);

    if (payload_len > data.len - pos.*) return error.Fallback;
    const end = pos.* + payload_len;
    const list_obj = py.PyList_New(0);
    if (list_obj == null) return error.PyErr;
    errdefer py.Py_DecRef(list_obj);

    while (pos.* < end) {
        const item = try rlpDecodeItem(data, pos, strict, depth + 1);
        const rc = za_list_append(list_obj, item);
        py.Py_DecRef(item);
        if (rc < 0) return error.PyErr;
    }
    if (pos.* != end) return error.Fallback;
    return list_obj;
}

export fn za_try_rlp_decode(module: Object, data_obj: Object, strict_int: c_int) Object {
    var slice: []const u8 = undefined;
    var view: py.Py_buffer = undefined;
    var has_buf = false;
    defer if (has_buf) k.za_release_buffer(&view);

    if (za_is_bytes_or_sub(data_obj) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(data_obj, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        slice = ptr[0..@intCast(sz)];
    } else if (za_is_bytearray_exact(data_obj) != 0) {
        var ptr: [*]const u8 = undefined;
        var len: usize = 0;
        if (k.za_get_readonly_buffer(data_obj, &ptr, &len, &view) != 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        has_buf = true;
        slice = ptr[0..len];
    } else {
        return k.za_return_fallback(module);
    }

    const strict = strict_int != 0;
    var pos: usize = 0;
    const item = rlpDecodeItem(slice, &pos, strict, 0) catch |err| switch (err) {
        error.Fallback => return k.za_return_fallback(module),
        error.PyErr => return null,
    };
    if (strict and pos != slice.len) {
        py.Py_DecRef(item);
        return k.za_return_fallback(module);
    }
    return item;
}

// ============================================================================
// 3. Generalized EVM ABI Static + Dynamic Encoder & Decoder
// ============================================================================

const MAX_ABI_FIELDS = 32;

const AbiPrimKind = enum(u8) {
    uint_n = 0,
    int_n = 1,
    address = 2,
    bool_ = 3,
    bytes_n = 4,
};

const AbiKind = enum(u8) {
    uint_n = 0,
    int_n = 1,
    address = 2,
    bool_ = 3,
    bytes_n = 4,
    dyn_bytes = 5,
    dyn_string = 6,
    dyn_array = 7,
    static_array = 8,
};

const AbiType = struct {
    kind: AbiKind,
    param: u16 = 0, // bit width, byte width, or static array length
    elem_kind: AbiPrimKind = .uint_n,
    elem_param: u16 = 0,

    inline fn isDynamic(self: AbiType) bool {
        return self.kind == .dyn_bytes or self.kind == .dyn_string or self.kind == .dyn_array;
    }

    inline fn headSize(self: AbiType) usize {
        return switch (self.kind) {
            .static_array => @as(usize, self.param) * 32,
            else => 32,
        };
    }
};

fn parseUintDec(s: []const u8) ?u16 {
    if (s.len == 0 or s.len > 4) return null;
    if (s.len > 1 and s[0] == '0') return null;
    var v: u32 = 0;
    for (s) |ch| {
        if (ch < '0' or ch > '9') return null;
        v = v * 10 + (ch - '0');
    }
    if (v > 65535) return null;
    return @intCast(v);
}

fn parsePrimType(s: []const u8) ?struct { kind: AbiPrimKind, param: u16 } {
    if (std.mem.eql(u8, s, "address")) return .{ .kind = .address, .param = 0 };
    if (std.mem.eql(u8, s, "bool")) return .{ .kind = .bool_, .param = 0 };
    if (std.mem.eql(u8, s, "uint")) return .{ .kind = .uint_n, .param = 256 };
    if (std.mem.eql(u8, s, "int")) return .{ .kind = .int_n, .param = 256 };
    if (s.len > 4 and std.mem.eql(u8, s[0..4], "uint")) {
        const bits = parseUintDec(s[4..]) orelse return null;
        if (bits >= 8 and bits <= 256 and (bits % 8) == 0) return .{ .kind = .uint_n, .param = bits };
        return null;
    }
    if (s.len > 3 and std.mem.eql(u8, s[0..3], "int")) {
        const bits = parseUintDec(s[3..]) orelse return null;
        if (bits >= 8 and bits <= 256 and (bits % 8) == 0) return .{ .kind = .int_n, .param = bits };
        return null;
    }
    if (s.len > 5 and std.mem.eql(u8, s[0..5], "bytes")) {
        const sz = parseUintDec(s[5..]) orelse return null;
        if (sz >= 1 and sz <= 32) return .{ .kind = .bytes_n, .param = sz };
        return null;
    }
    return null;
}

fn parseAbiType(s: []const u8) ?AbiType {
    if (std.mem.eql(u8, s, "bytes")) return .{ .kind = .dyn_bytes };
    if (std.mem.eql(u8, s, "string")) return .{ .kind = .dyn_string };
    if (s.len >= 3 and s[s.len - 1] == ']') {
        const lb = std.mem.lastIndexOfScalar(u8, s, '[') orelse return null;
        const base = parsePrimType(s[0..lb]) orelse return null;
        const inner = s[lb + 1 .. s.len - 1];
        if (inner.len == 0) {
            return .{ .kind = .dyn_array, .elem_kind = base.kind, .elem_param = base.param };
        }
        const arr_len = parseUintDec(inner) orelse return null;
        if (arr_len == 0 or arr_len > 256) return null;
        return .{ .kind = .static_array, .param = arr_len, .elem_kind = base.kind, .elem_param = base.param };
    }
    const prim = parsePrimType(s) orelse return null;
    return .{
        .kind = switch (prim.kind) {
            .uint_n => .uint_n,
            .int_n => .int_n,
            .address => .address,
            .bool_ => .bool_,
            .bytes_n => .bytes_n,
        },
        .param = prim.param,
    };
}

inline fn pad32(len: usize) usize {
    return (len + 31) & ~@as(usize, 31);
}

inline fn writeU64Word(word: *[32]u8, v: u64) void {
    @memset(word[0..24], 0);
    std.mem.writeInt(u64, word[24..32], v, .big);
}

inline fn writeUsizeWord(word: *[32]u8, v: usize) void {
    writeU64Word(word, @intCast(v));
}

fn readUsizeWord(word: *const [32]u8) ?usize {
    var hi: u8 = 0;
    for (word[0..24]) |b| hi |= b;
    if (hi != 0) return null;
    const v = std.mem.readInt(u64, word[24..32], .big);
    if (v > std.math.maxInt(usize)) return null;
    return @intCast(v);
}

fn encodePrimWord(module: Object, pkind: AbiPrimKind, param: u16, val: Object, word: *[32]u8) bool {
    switch (pkind) {
        .uint_n => {
            if (k.za_is_long_exact(val) == 0) return false;
            return za_long_to_be32(module, val, 0, param, word) == 0;
        },
        .int_n => {
            if (k.za_is_long_exact(val) == 0) return false;
            return za_long_to_be32(module, val, 1, param, word) == 0;
        },
        .bool_ => {
            if (k.za_is_bool(val) == 0) return false;
            @memset(word[0..31], 0);
            word[31] = if (py.PyObject_IsTrue(val) == 1) 1 else 0;
            return true;
        },
        .address => {
            @memset(word[0..12], 0);
            if (k.za_is_unicode_exact(val) != 0) {
                var sz: py.Py_ssize_t = 0;
                const ptr = py.PyUnicode_AsUTF8AndSize(val, &sz);
                if (ptr == null) {
                    py.PyErr_Clear();
                    return false;
                }
                const text = simd.strip0x(ptr[0..@intCast(sz)]);
                if (text.len != 40) return false;
                return simd.unhex(text, word[12..32]);
            }
            if (za_is_bytes_or_sub(val) != 0) {
                var ptr: [*c]u8 = null;
                var sz: py.Py_ssize_t = 0;
                if (py.PyBytes_AsStringAndSize(val, &ptr, &sz) < 0) {
                    py.PyErr_Clear();
                    return false;
                }
                if (sz != 20) return false;
                @memcpy(word[12..32], ptr[0..20]);
                return true;
            }
            return false;
        },
        .bytes_n => {
            const blen: usize = @intCast(param);
            if (za_is_bytes_or_sub(val) != 0) {
                var ptr: [*c]u8 = null;
                var sz: py.Py_ssize_t = 0;
                if (py.PyBytes_AsStringAndSize(val, &ptr, &sz) < 0) {
                    py.PyErr_Clear();
                    return false;
                }
                if (@as(usize, @intCast(sz)) != blen) return false;
                @memcpy(word[0..blen], ptr[0..blen]);
                if (blen < 32) @memset(word[blen..32], 0);
                return true;
            }
            if (za_is_bytearray_exact(val) != 0) {
                var ptr: [*]const u8 = undefined;
                var n: usize = 0;
                var view: py.Py_buffer = undefined;
                if (k.za_get_readonly_buffer(val, &ptr, &n, &view) != 0) {
                    py.PyErr_Clear();
                    return false;
                }
                defer k.za_release_buffer(&view);
                if (n != blen) return false;
                @memcpy(word[0..blen], ptr[0..blen]);
                if (blen < 32) @memset(word[blen..32], 0);
                return true;
            }
            return false;
        },
    }
}

inline fn getSeqLenAndKind(obj: Object) ?struct { len: usize, is_list: bool } {
    if (k.za_is_list_exact(obj) != 0) return .{ .len = @intCast(py.PyList_Size(obj)), .is_list = true };
    if (k.za_is_tuple_exact(obj) != 0) return .{ .len = @intCast(py.PyTuple_Size(obj)), .is_list = false };
    return null;
}

inline fn getSeqItem(obj: Object, is_list: bool, idx: usize) Object {
    return if (is_list) k.za_list_get_borrowed(obj, @intCast(idx)) else k.za_tuple_get_borrowed(obj, @intCast(idx));
}

export fn za_try_abi_encode(module: Object, types_obj: Object, values_obj: Object) Object {
    const tinfo = getSeqLenAndKind(types_obj) orelse return k.za_return_fallback(module);
    const vinfo = getSeqLenAndKind(values_obj) orelse return k.za_return_fallback(module);
    if (tinfo.len != vinfo.len or tinfo.len > MAX_ABI_FIELDS) return k.za_return_fallback(module);

    const n = tinfo.len;
    var types: [MAX_ABI_FIELDS]AbiType = undefined;
    var head_bytes: usize = 0;
    var tail_bytes: usize = 0;

    for (0..n) |i| {
        const tobj = getSeqItem(types_obj, tinfo.is_list, i);
        if (k.za_is_unicode_exact(tobj) == 0) return k.za_return_fallback(module);
        var tsz: py.Py_ssize_t = 0;
        const tptr = py.PyUnicode_AsUTF8AndSize(tobj, &tsz);
        if (tptr == null) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        const at = parseAbiType(tptr[0..@intCast(tsz)]) orelse {
            return tryAbiEncodeNested(module, types_obj, tinfo.len, tinfo.is_list, values_obj, vinfo.is_list);
        };
        types[i] = at;
        head_bytes += at.headSize();

        const val = getSeqItem(values_obj, vinfo.is_list, i);
        switch (at.kind) {
            .dyn_bytes => {
                if (za_is_bytes_or_sub(val) != 0) {
                    const bsz: usize = @intCast(py.PyBytes_Size(val));
                    tail_bytes += 32 + pad32(bsz);
                } else if (za_is_bytearray_exact(val) != 0) {
                    var ptr: [*]const u8 = undefined;
                    var blen: usize = 0;
                    var view: py.Py_buffer = undefined;
                    if (k.za_get_readonly_buffer(val, &ptr, &blen, &view) != 0) {
                        py.PyErr_Clear();
                        return k.za_return_fallback(module);
                    }
                    k.za_release_buffer(&view);
                    tail_bytes += 32 + pad32(blen);
                } else {
                    return k.za_return_fallback(module);
                }
            },
            .dyn_string => {
                if (k.za_is_unicode_exact(val) == 0) return k.za_return_fallback(module);
                var ssz: py.Py_ssize_t = 0;
                const sptr = py.PyUnicode_AsUTF8AndSize(val, &ssz);
                if (sptr == null) {
                    py.PyErr_Clear();
                    return k.za_return_fallback(module);
                }
                tail_bytes += 32 + pad32(@intCast(ssz));
            },
            .dyn_array => {
                const ainfo = getSeqLenAndKind(val) orelse return k.za_return_fallback(module);
                tail_bytes += 32 + ainfo.len * 32;
            },
            .static_array => {
                const ainfo = getSeqLenAndKind(val) orelse return k.za_return_fallback(module);
                if (ainfo.len != at.param) return k.za_return_fallback(module);
            },
            else => {},
        }
    }

    const total = head_bytes + tail_bytes;
    const out = py.PyBytes_FromStringAndSize(null, @intCast(total));
    if (out == null) return null;
    const dst = py.PyBytes_AsString(out)[0..total];

    var head_pos: usize = 0;
    var tail_pos: usize = head_bytes;

    for (0..n) |i| {
        const at = types[i];
        const val = getSeqItem(values_obj, vinfo.is_list, i);
        switch (at.kind) {
            .uint_n, .int_n, .address, .bool_, .bytes_n => {
                const pkind: AbiPrimKind = @enumFromInt(@intFromEnum(at.kind));
                if (!encodePrimWord(module, pkind, at.param, val, dst[head_pos..][0..32])) {
                    py.Py_DecRef(out);
                    return k.za_return_fallback(module);
                }
                head_pos += 32;
            },
            .static_array => {
                const ainfo = getSeqLenAndKind(val).?;
                for (0..ainfo.len) |j| {
                    const elem = getSeqItem(val, ainfo.is_list, j);
                    if (!encodePrimWord(module, at.elem_kind, at.elem_param, elem, dst[head_pos..][0..32])) {
                        py.Py_DecRef(out);
                        return k.za_return_fallback(module);
                    }
                    head_pos += 32;
                }
            },
            .dyn_bytes => {
                writeU64Word(dst[head_pos..][0..32], @intCast(tail_pos));
                head_pos += 32;
                if (za_is_bytes_or_sub(val) != 0) {
                    var ptr: [*c]u8 = null;
                    var sz: py.Py_ssize_t = 0;
                    if (py.PyBytes_AsStringAndSize(val, &ptr, &sz) < 0) {
                        py.PyErr_Clear();
                        py.Py_DecRef(out);
                        return k.za_return_fallback(module);
                    }
                    const blen: usize = @intCast(sz);
                    const padded = pad32(blen);
                    writeU64Word(dst[tail_pos..][0..32], @intCast(blen));
                    tail_pos += 32;
                    if (blen > 0) @memcpy(dst[tail_pos .. tail_pos + blen], ptr[0..blen]);
                    if (padded > blen) @memset(dst[tail_pos + blen .. tail_pos + padded], 0);
                    tail_pos += padded;
                } else {
                    var ptr: [*]const u8 = undefined;
                    var blen: usize = 0;
                    var view: py.Py_buffer = undefined;
                    if (k.za_get_readonly_buffer(val, &ptr, &blen, &view) != 0) {
                        py.PyErr_Clear();
                        py.Py_DecRef(out);
                        return k.za_return_fallback(module);
                    }
                    defer k.za_release_buffer(&view);
                    const padded = pad32(blen);
                    writeU64Word(dst[tail_pos..][0..32], @intCast(blen));
                    tail_pos += 32;
                    if (blen > 0) @memcpy(dst[tail_pos .. tail_pos + blen], ptr[0..blen]);
                    if (padded > blen) @memset(dst[tail_pos + blen .. tail_pos + padded], 0);
                    tail_pos += padded;
                }
            },
            .dyn_string => {
                writeU64Word(dst[head_pos..][0..32], @intCast(tail_pos));
                head_pos += 32;
                var ssz: py.Py_ssize_t = 0;
                const sptr = py.PyUnicode_AsUTF8AndSize(val, &ssz);
                if (sptr == null) {
                    py.PyErr_Clear();
                    py.Py_DecRef(out);
                    return k.za_return_fallback(module);
                }
                const slen: usize = @intCast(ssz);
                const padded = pad32(slen);
                writeU64Word(dst[tail_pos..][0..32], @intCast(slen));
                tail_pos += 32;
                if (slen > 0) @memcpy(dst[tail_pos .. tail_pos + slen], sptr[0..slen]);
                if (padded > slen) @memset(dst[tail_pos + slen .. tail_pos + padded], 0);
                tail_pos += padded;
            },
            .dyn_array => {
                writeU64Word(dst[head_pos..][0..32], @intCast(tail_pos));
                head_pos += 32;
                const ainfo = getSeqLenAndKind(val).?;
                writeU64Word(dst[tail_pos..][0..32], @intCast(ainfo.len));
                tail_pos += 32;
                for (0..ainfo.len) |j| {
                    const elem = getSeqItem(val, ainfo.is_list, j);
                    if (!encodePrimWord(module, at.elem_kind, at.elem_param, elem, dst[tail_pos..][0..32])) {
                        py.Py_DecRef(out);
                        return k.za_return_fallback(module);
                    }
                    tail_pos += 32;
                }
            },
        }
    }
    return out;
}

fn decodeU256Word(module: Object, word: *const [32]u8) Object {
    const number = std.mem.readInt(u256, word, .big);
    if (number <= std.math.maxInt(u64)) {
        return py.PyLong_FromUnsignedLongLong(@intCast(number));
    }
    const limbs = [4]u64{
        @truncate(number >> 192),
        @truncate(number >> 128),
        @truncate(number >> 64),
        @truncate(number),
    };
    const first: usize = if (limbs[0] != 0) 0 else if (limbs[1] != 0) 1 else 2;
    return k.za_long_from_limbs(module, limbs[first..].ptr, limbs.len - first);
}

fn decodeI256Word(module: Object, word: *const [32]u8) Object {
    if ((word[0] & 0x80) == 0) {
        return decodeU256Word(module, word);
    }
    var top_all_ff: u8 = 0xff;
    for (word[0..24]) |b| top_all_ff &= b;
    if (top_all_ff == 0xff and (word[24] & 0x80) != 0) {
        const low_u64 = std.mem.readInt(u64, word[24..32], .big);
        return py.PyLong_FromLongLong(@bitCast(low_u64));
    }
    const number = std.mem.readInt(u256, word, .big);
    const mag: u256 = (~number) +% 1;
    const limbs = [4]u64{
        @truncate(mag >> 192),
        @truncate(mag >> 128),
        @truncate(mag >> 64),
        @truncate(mag),
    };
    const first: usize = if (limbs[0] != 0) 0 else if (limbs[1] != 0) 1 else if (limbs[2] != 0) 2 else 3;
    const pos = k.za_long_from_limbs(module, limbs[first..].ptr, limbs.len - first);
    if (pos == null) return null;
    const neg = py.PyNumber_Negative(pos);
    py.Py_DecRef(pos);
    return neg;
}

inline fn wrapIf(cls: Object, raw: Object) Object {
    if (raw == null) return null;
    if (cls == null) return raw;
    const wrapped = za_call_one(cls, raw);
    py.Py_DecRef(raw);
    return wrapped;
}

fn decodePrimWord(
    module: Object,
    pkind: AbiPrimKind,
    param: u16,
    word: *const [32]u8,
    strict: bool,
    checksum_addr: bool,
    currency_cls: Object,
    hexbytes_cls: Object,
) RlpDecodeErr!Object {
    _ = strict; // eth_abi validates canonical primitive padding in both strict=True and strict=False
    switch (pkind) {
        .address => {
            var acc: u8 = 0;
            for (word[0..12]) |b| acc |= b;
            if (acc != 0) return error.Fallback;
            var text: [42]u8 = undefined;
            formatAddress(word[12..32], checksum_addr, &text);
            const res = py.PyUnicode_FromStringAndSize(&text, 42);
            if (res == null) return error.PyErr;
            return res;
        },
        .uint_n => {
            if (param < 256) {
                const pad_bytes: usize = 32 - (@as(usize, param) / 8);
                var acc: u8 = 0;
                for (word[0..pad_bytes]) |b| acc |= b;
                if (acc != 0) return error.Fallback;
            }
            const raw = decodeU256Word(module, word);
            if (raw == null) return error.PyErr;
            const res = wrapIf(currency_cls, raw);
            if (res == null) return error.PyErr;
            return res;
        },
        .int_n => {
            if (param < 256) {
                const pad_bytes: usize = 32 - (@as(usize, param) / 8);
                const expected: u8 = if ((word[pad_bytes] & 0x80) != 0) 0xff else 0x00;
                var diff: u8 = 0;
                for (word[0..pad_bytes]) |b| diff |= (b ^ expected);
                if (diff != 0) return error.Fallback;
            }
            const raw = decodeI256Word(module, word);
            if (raw == null) return error.PyErr;
            const res = wrapIf(currency_cls, raw);
            if (res == null) return error.PyErr;
            return res;
        },
        .bool_ => {
            var acc: u8 = 0;
            for (word[0..31]) |b| acc |= b;
            if (acc != 0 or word[31] > 1) return error.Fallback;
            return k.za_return_bool(if (word[31] == 1) 1 else 0);
        },
        .bytes_n => {
            const blen: usize = @intCast(param);
            if (blen < 32) {
                var acc: u8 = 0;
                for (word[blen..32]) |b| acc |= b;
                if (acc != 0) return error.Fallback;
            }
            const raw = py.PyBytes_FromStringAndSize(word.ptr, @intCast(blen));
            if (raw == null) return error.PyErr;
            const res = wrapIf(hexbytes_cls, raw);
            if (res == null) return error.PyErr;
            return res;
        },
    }
}


// Charge each output slot before allocating its container and each dynamic
// leaf before copying it. Aliased tails must share a budget across all roots.
const DecodeBudget = struct {
    remaining: usize,

    fn init(len: usize) DecodeBudget {
        return .{ .remaining = @min(len *| 8, 16 << 20) };
    }

    fn take(self: *DecodeBudget, bytes: usize) bool {
        if (bytes > self.remaining) return false;
        self.remaining -= bytes;
        return true;
    }
};

export fn za_try_abi_decode(
    module: Object,
    types_obj: Object,
    data_obj: Object,
    strict_int: c_int,
    checksum_addr_int: c_int,
    currency_cls: Object,
    hexbytes_cls: Object,
    names_obj: Object,
) Object {
    const tinfo = getSeqLenAndKind(types_obj) orelse return k.za_return_fallback(module);
    if (tinfo.len > MAX_ABI_FIELDS) return k.za_return_fallback(module);
    const n = tinfo.len;

    const as_dict = names_obj != null;
    if (as_dict) {
        if (k.za_is_tuple_exact(names_obj) == 0 or @as(usize, @intCast(py.PyTuple_Size(names_obj))) != n) {
            return k.za_return_fallback(module);
        }
    }

    var data: []const u8 = undefined;
    var view: py.Py_buffer = undefined;
    var has_buf = false;
    defer if (has_buf) k.za_release_buffer(&view);

    if (za_is_bytes_or_sub(data_obj) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(data_obj, &ptr, &sz) < 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        data = ptr[0..@intCast(sz)];
    } else if (za_is_bytearray_exact(data_obj) != 0) {
        var ptr: [*]const u8 = undefined;
        var len: usize = 0;
        if (k.za_get_readonly_buffer(data_obj, &ptr, &len, &view) != 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        has_buf = true;
        data = ptr[0..len];
    } else {
        return k.za_return_fallback(module);
    }

    var types: [MAX_ABI_FIELDS]AbiType = undefined;
    var head_bytes: usize = 0;
    for (0..n) |i| {
        const tobj = getSeqItem(types_obj, tinfo.is_list, i);
        if (k.za_is_unicode_exact(tobj) == 0) return k.za_return_fallback(module);
        var tsz: py.Py_ssize_t = 0;
        const tptr = py.PyUnicode_AsUTF8AndSize(tobj, &tsz);
        if (tptr == null) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        const at = parseAbiType(tptr[0..@intCast(tsz)]) orelse {
            if (as_dict) return k.za_return_fallback(module);
            return tryAbiDecodeNested(
                module, types_obj, n, tinfo.is_list, data,
                strict_int != 0, checksum_addr_int != 0, currency_cls, hexbytes_cls,
            );
        };
        types[i] = at;
        head_bytes += at.headSize();
    }

    if (data.len < head_bytes) return k.za_return_fallback(module);
    var budget = DecodeBudget.init(data.len);
    if (!budget.take(head_bytes)) return k.za_return_fallback(module);
    const strict = strict_int != 0;
    const checksum_addr = checksum_addr_int != 0;

    const out_container = if (as_dict) py.PyDict_New() else py.PyTuple_New(@intCast(n));
    if (out_container == null) return null;

    var head_pos: usize = 0;
    for (0..n) |i| {
        const at = types[i];
        const decoded: Object = blk: {
            switch (at.kind) {
                .uint_n, .int_n, .address, .bool_, .bytes_n => {
                    const pkind: AbiPrimKind = @enumFromInt(@intFromEnum(at.kind));
                    const w: *const [32]u8 = data[head_pos..][0..32];
                    head_pos += 32;
                    break :blk decodePrimWord(
                        module, pkind, at.param, w, strict, checksum_addr, currency_cls, hexbytes_cls,
                    ) catch |err| {
                        py.Py_DecRef(out_container);
                        return if (err == error.Fallback) k.za_return_fallback(module) else null;
                    };
                },
                .static_array => {
                    const count: usize = @intCast(at.param);
                    const seq = if (as_dict) py.PyList_New(@intCast(count)) else py.PyTuple_New(@intCast(count));
                    if (seq == null) {
                        py.Py_DecRef(out_container);
                        return null;
                    }
                    for (0..count) |j| {
                        const w: *const [32]u8 = data[head_pos..][0..32];
                        head_pos += 32;
                        const elem = decodePrimWord(
                            module, at.elem_kind, at.elem_param, w, strict, checksum_addr, currency_cls, hexbytes_cls,
                        ) catch |err| {
                            py.Py_DecRef(seq);
                            py.Py_DecRef(out_container);
                            return if (err == error.Fallback) k.za_return_fallback(module) else null;
                        };
                        if (as_dict) k.za_list_set_steal(seq, @intCast(j), elem) else k.za_tuple_set_steal(seq, @intCast(j), elem);
                    }
                    break :blk seq;
                },
                .dyn_bytes, .dyn_string => {
                    const off = readUsizeWord(data[head_pos..][0..32]) orelse {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    };
                    head_pos += 32;
                    if (off < head_bytes or off > data.len or data.len - off < 32) {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    }
                    const blen = readUsizeWord(data[off..][0..32]) orelse {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    };
                    const body_start = off + 32;
                    if (!budget.take(blen)) {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    }
                    const padded = pad32(blen);
                    if (padded > data.len - body_start) {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    }
                    if (strict) {
                        var pad_acc: u8 = 0;
                        for (data[body_start + blen .. body_start + padded]) |b| pad_acc |= b;
                        if (pad_acc != 0) {
                            py.Py_DecRef(out_container);
                            return k.za_return_fallback(module);
                        }
                    }
                    if (at.kind == .dyn_bytes) {
                        const raw = py.PyBytes_FromStringAndSize(data[body_start..].ptr, @intCast(blen));
                        const wrapped = wrapIf(hexbytes_cls, raw);
                        if (wrapped == null) {
                            py.Py_DecRef(out_container);
                            return null;
                        }
                        break :blk wrapped;
                    } else {
                        const s = py.PyUnicode_FromStringAndSize(data[body_start..].ptr, @intCast(blen));
                        if (s == null) {
                            if (py.PyErr_ExceptionMatches(py.PyExc_UnicodeDecodeError) == 0) {
                                py.Py_DecRef(out_container);
                                return null;
                            }
                            // Invalid UTF-8: let stock decoder raise exact exception
                            py.PyErr_Clear();
                            py.Py_DecRef(out_container);
                            return k.za_return_fallback(module);
                        }
                        break :blk s;
                    }
                },
                .dyn_array => {
                    const off = readUsizeWord(data[head_pos..][0..32]) orelse {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    };
                    head_pos += 32;
                    if (off < head_bytes or off > data.len or data.len - off < 32) {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    }
                    const count = readUsizeWord(data[off..][0..32]) orelse {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    };
                    const body_start = off + 32;
                    if (count > (data.len - body_start) / 32 or !budget.take(count * 32)) {
                        py.Py_DecRef(out_container);
                        return k.za_return_fallback(module);
                    }
                    const seq = if (as_dict) py.PyList_New(@intCast(count)) else py.PyTuple_New(@intCast(count));
                    if (seq == null) {
                        py.Py_DecRef(out_container);
                        return null;
                    }
                    for (0..count) |j| {
                        const w: *const [32]u8 = data[body_start + j * 32 ..][0..32];
                        const elem = decodePrimWord(
                            module, at.elem_kind, at.elem_param, w, strict, checksum_addr, currency_cls, hexbytes_cls,
                        ) catch |err| {
                            py.Py_DecRef(seq);
                            py.Py_DecRef(out_container);
                            return if (err == error.Fallback) k.za_return_fallback(module) else null;
                        };
                        if (as_dict) k.za_list_set_steal(seq, @intCast(j), elem) else k.za_tuple_set_steal(seq, @intCast(j), elem);
                    }
                    break :blk seq;
                },
            }
        };

        if (as_dict) {
            const key = k.za_tuple_get_borrowed(names_obj, @intCast(i));
            const rc = py.PyDict_SetItem(out_container, key, decoded);
            py.Py_DecRef(decoded);
            if (rc < 0) {
                py.Py_DecRef(out_container);
                return null;
            }
        } else {
            k.za_tuple_set_steal(out_container, @intCast(i), decoded);
        }
    }
    return out_container;
}

// =========================================================================
// Recursive Nested EVM ABI Codec (Tuples & Nested Dynamic/Static Arrays)
// =========================================================================

const MAX_ABI_NODES: usize = 64;
const MAX_ABI_DEPTH: usize = 8;

const NodeKind = enum(u8) {
    prim,
    dyn_bytes,
    dyn_string,
    dyn_array,
    static_array,
    tuple,
};

const AbiNode = struct {
    kind: NodeKind,
    is_dynamic: bool,
    prim_kind: AbiPrimKind = .uint_n,
    param: u16 = 0, // bit/byte width or static array count
    head_size: usize = 32,
    child_start: u8 = 0, // single child idx (arrays) or index into children[] (tuple)
    child_count: u8 = 0,
};

const AbiArena = struct {
    nodes: [MAX_ABI_NODES]AbiNode = undefined,
    node_len: u8 = 0,
    children: [MAX_ABI_NODES]u8 = undefined,
    child_len: u8 = 0,

    fn addNode(self: *AbiArena, node: AbiNode) ?u8 {
        if (self.node_len >= MAX_ABI_NODES) return null;
        const idx = self.node_len;
        self.nodes[idx] = node;
        self.node_len += 1;
        return idx;
    }

    fn parse(self: *AbiArena, raw: []const u8, depth: usize) ?u8 {
        if (depth > MAX_ABI_DEPTH or raw.len == 0) return null;
        const s = std.mem.trim(u8, raw, " ");
        if (s.len == 0) return null;

        // 1. Check trailing array suffix `[...]` at top-level bracket depth
        if (s[s.len - 1] == ']') {
            const lb = std.mem.lastIndexOfScalar(u8, s, '[') orelse return null;
            const elem_idx = self.parse(s[0..lb], depth + 1) orelse return null;
            const elem = self.nodes[elem_idx];
            const inner = s[lb + 1 .. s.len - 1];
            if (inner.len == 0) {
                return self.addNode(.{
                    .kind = .dyn_array,
                    .is_dynamic = true,
                    .head_size = 32,
                    .child_start = elem_idx,
                    .child_count = 1,
                });
            }
            const arr_len = parseUintDec(inner) orelse return null;
            if (arr_len == 0 or arr_len > 256) return null;
            const is_dyn = elem.is_dynamic;
            // Reject oversized static layouts before multiplying dimensions.
            if (!is_dyn and elem.head_size > (16 << 20) / @as(usize, arr_len)) return null;
            const hs: usize = if (is_dyn) 32 else @as(usize, arr_len) * elem.head_size;
            return self.addNode(.{
                .kind = .static_array,
                .is_dynamic = is_dyn,
                .param = arr_len,
                .head_size = hs,
                .child_start = elem_idx,
                .child_count = 1,
            });
        }

        // 2. Tuple `(T1,T2,...)`
        if (s[0] == '(' and s[s.len - 1] == ')') {
            const body = s[1 .. s.len - 1];
            if (body.len == 0) return null;
            var local_kids: [MAX_ABI_FIELDS]u8 = undefined;
            var kcnt: usize = 0;
            var start: usize = 0;
            var paren: usize = 0;
            var is_dyn = false;
            var sum_head: usize = 0;
            for (body, 0..) |ch, i| {
                if (ch == '(') {
                    paren += 1;
                } else if (ch == ')') {
                    if (paren == 0) return null;
                    paren -= 1;
                } else if (ch == ',' and paren == 0) {
                    if (kcnt >= MAX_ABI_FIELDS) return null;
                    const kid = self.parse(body[start..i], depth + 1) orelse return null;
                    local_kids[kcnt] = kid;
                    kcnt += 1;
                    if (self.nodes[kid].is_dynamic) is_dyn = true;
                    sum_head += self.nodes[kid].head_size;
                    start = i + 1;
                }
            }
            if (paren != 0 or kcnt >= MAX_ABI_FIELDS) return null;
            const last_kid = self.parse(body[start..], depth + 1) orelse return null;
            local_kids[kcnt] = last_kid;
            kcnt += 1;
            if (self.nodes[last_kid].is_dynamic) is_dyn = true;
            sum_head += self.nodes[last_kid].head_size;

            if (@as(usize, self.child_len) + kcnt > MAX_ABI_NODES) return null;
            const cstart = self.child_len;
            for (0..kcnt) |i| {
                self.children[self.child_len] = local_kids[i];
                self.child_len += 1;
            }
            return self.addNode(.{
                .kind = .tuple,
                .is_dynamic = is_dyn,
                .head_size = if (is_dyn) 32 else sum_head,
                .child_start = cstart,
                .child_count = @intCast(kcnt),
            });
        }

        // 3. Leaf types
        if (std.mem.eql(u8, s, "bytes")) {
            return self.addNode(.{ .kind = .dyn_bytes, .is_dynamic = true, .head_size = 32 });
        }
        if (std.mem.eql(u8, s, "string")) {
            return self.addNode(.{ .kind = .dyn_string, .is_dynamic = true, .head_size = 32 });
        }
        const prim = parsePrimType(s) orelse return null;
        return self.addNode(.{
            .kind = .prim,
            .is_dynamic = false,
            .prim_kind = prim.kind,
            .param = prim.param,
            .head_size = 32,
        });
    }
};

fn nestedMeasureValue(arena: *const AbiArena, idx: u8, val: Object, depth: usize) ?usize {
    if (depth > MAX_ABI_DEPTH) return null;
    const node = arena.nodes[idx];
    switch (node.kind) {
        .prim => return 32,
        .dyn_bytes => {
            if (za_is_bytes_or_sub(val) != 0) {
                const sz: usize = @intCast(py.PyBytes_Size(val));
                return 32 + pad32(sz);
            }
            return null;
        },
        .dyn_string => {
            if (k.za_is_unicode_exact(val) == 0) return null;
            var sz: py.Py_ssize_t = 0;
            if (py.PyUnicode_AsUTF8AndSize(val, &sz) == null) {
                py.PyErr_Clear();
                return null;
            }
            return 32 + pad32(@intCast(sz));
        },
        .dyn_array => {
            const info = getSeqLenAndKind(val) orelse return null;
            const elem = arena.nodes[node.child_start];
            var total: usize = 32;
            if (!elem.is_dynamic) {
                // Still validate element counts recursively if static tuple/array
                if (elem.kind == .prim) {
                    total += info.len * 32;
                } else {
                    for (0..info.len) |i| {
                        const sz = nestedMeasureValue(arena, node.child_start, getSeqItem(val, info.is_list, i), depth + 1) orelse return null;
                        total += sz;
                    }
                }
            } else {
                total += info.len * 32;
                for (0..info.len) |i| {
                    const sz = nestedMeasureValue(arena, node.child_start, getSeqItem(val, info.is_list, i), depth + 1) orelse return null;
                    total += sz;
                }
            }
            return total;
        },
        .static_array => {
            const info = getSeqLenAndKind(val) orelse return null;
            if (info.len != node.param) return null;
            const elem = arena.nodes[node.child_start];
            var total: usize = 0;
            if (!elem.is_dynamic) {
                for (0..info.len) |i| {
                    const sz = nestedMeasureValue(arena, node.child_start, getSeqItem(val, info.is_list, i), depth + 1) orelse return null;
                    total += sz;
                }
            } else {
                total += info.len * 32;
                for (0..info.len) |i| {
                    const sz = nestedMeasureValue(arena, node.child_start, getSeqItem(val, info.is_list, i), depth + 1) orelse return null;
                    total += sz;
                }
            }
            return total;
        },
        .tuple => {
            const info = getSeqLenAndKind(val) orelse return null;
            if (info.len != node.child_count) return null;
            var total: usize = 0;
            for (0..node.child_count) |i| {
                const kid = arena.children[node.child_start + i];
                const knode = arena.nodes[kid];
                const item = getSeqItem(val, info.is_list, i);
                if (knode.is_dynamic) {
                    const tail_sz = nestedMeasureValue(arena, kid, item, depth + 1) orelse return null;
                    total += 32 + tail_sz;
                } else {
                    const sz = nestedMeasureValue(arena, kid, item, depth + 1) orelse return null;
                    total += sz;
                }
            }
            return total;
        },
    }
}

fn nestedEncodeValue(module: Object, arena: *const AbiArena, idx: u8, val: Object, dst: []u8, depth: usize) ?usize {
    if (depth > MAX_ABI_DEPTH) return null;
    const node = arena.nodes[idx];
    switch (node.kind) {
        .prim => {
            if (dst.len < 32) return null;
            if (!encodePrimWord(module, node.prim_kind, node.param, val, dst[0..32])) return null;
            return 32;
        },
        .dyn_bytes => {
            if (za_is_bytes_or_sub(val) == 0) return null;
            var ptr: [*c]u8 = null;
            var sz: py.Py_ssize_t = 0;
            if (py.PyBytes_AsStringAndSize(val, &ptr, &sz) < 0) {
                py.PyErr_Clear();
                return null;
            }
            const blen: usize = @intCast(sz);
            const padded = pad32(blen);
            if (dst.len < 32 + padded) return null;
            writeUsizeWord(dst[0..32], blen);
            if (blen > 0) @memcpy(dst[32 .. 32 + blen], ptr[0..blen]);
            if (padded > blen) @memset(dst[32 + blen .. 32 + padded], 0);
            return 32 + padded;
        },
        .dyn_string => {
            if (k.za_is_unicode_exact(val) == 0) return null;
            var sz: py.Py_ssize_t = 0;
            const ptr = py.PyUnicode_AsUTF8AndSize(val, &sz);
            if (ptr == null) {
                py.PyErr_Clear();
                return null;
            }
            const slen: usize = @intCast(sz);
            const padded = pad32(slen);
            if (dst.len < 32 + padded) return null;
            writeUsizeWord(dst[0..32], slen);
            if (slen > 0) @memcpy(dst[32 .. 32 + slen], ptr[0..slen]);
            if (padded > slen) @memset(dst[32 + slen .. 32 + padded], 0);
            return 32 + padded;
        },
        .dyn_array => {
            const info = getSeqLenAndKind(val) orelse return null;
            if (dst.len < 32) return null;
            writeUsizeWord(dst[0..32], info.len);
            const body = dst[32..];
            const elem = arena.nodes[node.child_start];
            if (!elem.is_dynamic) {
                var pos: usize = 0;
                for (0..info.len) |i| {
                    const written = nestedEncodeValue(module, arena, node.child_start, getSeqItem(val, info.is_list, i), body[pos..], depth + 1) orelse return null;
                    pos += written;
                }
                return 32 + pos;
            } else {
                const head_total = info.len * 32;
                if (body.len < head_total) return null;
                var tail_pos: usize = head_total;
                for (0..info.len) |i| {
                    writeUsizeWord(body[i * 32 ..][0..32], tail_pos);
                    const written = nestedEncodeValue(module, arena, node.child_start, getSeqItem(val, info.is_list, i), body[tail_pos..], depth + 1) orelse return null;
                    tail_pos += written;
                }
                return 32 + tail_pos;
            }
        },
        .static_array => {
            const info = getSeqLenAndKind(val) orelse return null;
            if (info.len != node.param) return null;
            const elem = arena.nodes[node.child_start];
            if (!elem.is_dynamic) {
                var pos: usize = 0;
                for (0..info.len) |i| {
                    const written = nestedEncodeValue(module, arena, node.child_start, getSeqItem(val, info.is_list, i), dst[pos..], depth + 1) orelse return null;
                    pos += written;
                }
                return pos;
            } else {
                const head_total = info.len * 32;
                if (dst.len < head_total) return null;
                var tail_pos: usize = head_total;
                for (0..info.len) |i| {
                    writeUsizeWord(dst[i * 32 ..][0..32], tail_pos);
                    const written = nestedEncodeValue(module, arena, node.child_start, getSeqItem(val, info.is_list, i), dst[tail_pos..], depth + 1) orelse return null;
                    tail_pos += written;
                }
                return tail_pos;
            }
        },
        .tuple => {
            const info = getSeqLenAndKind(val) orelse return null;
            if (info.len != node.child_count) return null;
            var head_total: usize = 0;
            for (0..node.child_count) |i| {
                const kid = arena.children[node.child_start + i];
                head_total += arena.nodes[kid].head_size;
            }
            if (dst.len < head_total) return null;
            var head_pos: usize = 0;
            var tail_pos: usize = head_total;
            for (0..node.child_count) |i| {
                const kid = arena.children[node.child_start + i];
                const knode = arena.nodes[kid];
                const item = getSeqItem(val, info.is_list, i);
                if (knode.is_dynamic) {
                    writeUsizeWord(dst[head_pos..][0..32], tail_pos);
                    head_pos += 32;
                    const written = nestedEncodeValue(module, arena, kid, item, dst[tail_pos..], depth + 1) orelse return null;
                    tail_pos += written;
                } else {
                    const written = nestedEncodeValue(module, arena, kid, item, dst[head_pos..], depth + 1) orelse return null;
                    head_pos += written;
                }
            }
            return tail_pos;
        },
    }
}

fn tryAbiEncodeNested(
    module: Object,
    types_obj: Object,
    n: usize,
    t_is_list: bool,
    values_obj: Object,
    v_is_list: bool,
) Object {
    var arena = AbiArena{};
    var roots: [MAX_ABI_FIELDS]u8 = undefined;
    var head_total: usize = 0;
    var tail_total: usize = 0;

    for (0..n) |i| {
        const tobj = getSeqItem(types_obj, t_is_list, i);
        if (k.za_is_unicode_exact(tobj) == 0) return k.za_return_fallback(module);
        var tsz: py.Py_ssize_t = 0;
        const tptr = py.PyUnicode_AsUTF8AndSize(tobj, &tsz);
        if (tptr == null) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        const root_idx = arena.parse(tptr[0..@intCast(tsz)], 0) orelse return k.za_return_fallback(module);
        roots[i] = root_idx;
        const rnode = arena.nodes[root_idx];
        const val = getSeqItem(values_obj, v_is_list, i);
        if (rnode.is_dynamic) {
            head_total += 32;
            const sz = nestedMeasureValue(&arena, root_idx, val, 0) orelse return k.za_return_fallback(module);
            tail_total += sz;
        } else {
            const sz = nestedMeasureValue(&arena, root_idx, val, 0) orelse return k.za_return_fallback(module);
            head_total += sz;
        }
    }

    const total = head_total + tail_total;
    const out = py.PyBytes_FromStringAndSize(null, @intCast(total));
    if (out == null) return null;
    const dst = py.PyBytes_AsString(out)[0..total];

    var head_pos: usize = 0;
    var tail_pos: usize = head_total;
    for (0..n) |i| {
        const ridx = roots[i];
        const rnode = arena.nodes[ridx];
        const val = getSeqItem(values_obj, v_is_list, i);
        if (rnode.is_dynamic) {
            writeUsizeWord(dst[head_pos..][0..32], tail_pos);
            head_pos += 32;
            const written = nestedEncodeValue(module, &arena, ridx, val, dst[tail_pos..], 0) orelse {
                py.Py_DecRef(out);
                return k.za_return_fallback(module);
            };
            tail_pos += written;
        } else {
            const written = nestedEncodeValue(module, &arena, ridx, val, dst[head_pos..], 0) orelse {
                py.Py_DecRef(out);
                return k.za_return_fallback(module);
            };
            head_pos += written;
        }
    }
    return out;
}

fn nestedDecodeValue(
    module: Object,
    arena: *const AbiArena,
    idx: u8,
    data: []const u8,
    strict: bool,
    checksum_addr: bool,
    currency_cls: Object,
    hexbytes_cls: Object,
    budget: *DecodeBudget,
    depth: usize,
) error{ Fallback, PyErr }!Object {
    if (depth > MAX_ABI_DEPTH) return error.Fallback;
    const node = arena.nodes[idx];
    switch (node.kind) {
        .prim => {
            if (data.len < 32) return error.Fallback;
            return decodePrimWord(
                module, node.prim_kind, node.param, data[0..32],
                strict, checksum_addr, currency_cls, hexbytes_cls,
            );
        },
        .dyn_bytes, .dyn_string => {
            if (data.len < 32) return error.Fallback;
            const blen = readUsizeWord(data[0..32]) orelse return error.Fallback;
            const body = data[32..];
            if (blen > body.len or !budget.take(blen)) return error.Fallback;
            const padded = pad32(blen);
            if (padded > body.len) return error.Fallback;
            // eth-abi applies strict=False to the top-level decoder only.
            if (strict or depth != 0) {
                var acc: u8 = 0;
                for (body[blen..padded]) |b| acc |= b;
                if (acc != 0) return error.Fallback;
            }
            if (node.kind == .dyn_bytes) {
                const raw = py.PyBytes_FromStringAndSize(body.ptr, @intCast(blen));
                return wrapIf(hexbytes_cls, raw) orelse return error.PyErr;
            } else {
                const s = py.PyUnicode_FromStringAndSize(body.ptr, @intCast(blen));
                if (s == null) {
                    if (py.PyErr_ExceptionMatches(py.PyExc_UnicodeDecodeError) == 0) return error.PyErr;
                    py.PyErr_Clear();
                    return error.Fallback;
                }
                return s;
            }
        },
        .dyn_array => {
            if (data.len < 32) return error.Fallback;
            const count = readUsizeWord(data[0..32]) orelse return error.Fallback;
            const body = data[32..];
            const elem = arena.nodes[node.child_start];
            const elem_head = elem.head_size;
            if (elem_head == 0 or count > body.len / elem_head) return error.Fallback;
            const arr_head_total = count * elem_head;
            if (!budget.take(count * 32)) return error.Fallback;
            const tup = py.PyTuple_New(@intCast(count));
            if (tup == null) return error.PyErr;
            errdefer py.Py_DecRef(tup);
            for (0..count) |i| {
                const slot_off = i * elem_head;
                const item = if (elem.is_dynamic) blk: {
                    const rel_off = readUsizeWord(body[slot_off..][0..32]) orelse return error.Fallback;
                    if (rel_off < arr_head_total or rel_off > body.len) return error.Fallback;
                    break :blk try nestedDecodeValue(
                        module, arena, node.child_start, body[rel_off..],
                        strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                    );
                } else try nestedDecodeValue(
                    module, arena, node.child_start, body[slot_off..],
                    strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                );
                k.za_tuple_set_steal(tup, @intCast(i), item);
            }
            return tup;
        },
        .static_array => {
            const count: usize = @intCast(node.param);
            const elem = arena.nodes[node.child_start];
            const elem_head = elem.head_size;
            if (elem_head == 0 or count > data.len / elem_head) return error.Fallback;
            const arr_head_total = count * elem_head;
            if (!budget.take(count * 32)) return error.Fallback;
            const tup = py.PyTuple_New(@intCast(count));
            if (tup == null) return error.PyErr;
            errdefer py.Py_DecRef(tup);
            for (0..count) |i| {
                const slot_off = i * elem_head;
                const item = if (elem.is_dynamic) blk: {
                    const rel_off = readUsizeWord(data[slot_off..][0..32]) orelse return error.Fallback;
                    if (rel_off < arr_head_total or rel_off > data.len) return error.Fallback;
                    break :blk try nestedDecodeValue(
                        module, arena, node.child_start, data[rel_off..],
                        strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                    );
                } else try nestedDecodeValue(
                    module, arena, node.child_start, data[slot_off..],
                    strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                );
                k.za_tuple_set_steal(tup, @intCast(i), item);
            }
            return tup;
        },
        .tuple => {
            var head_total: usize = 0;
            for (0..node.child_count) |i| {
                head_total += arena.nodes[arena.children[node.child_start + i]].head_size;
            }
            if (data.len < head_total) return error.Fallback;
            if (!budget.take(@as(usize, node.child_count) * 32)) return error.Fallback;
            const tup = py.PyTuple_New(@intCast(node.child_count));
            if (tup == null) return error.PyErr;
            errdefer py.Py_DecRef(tup);
            var head_pos: usize = 0;
            for (0..node.child_count) |i| {
                const kid = arena.children[node.child_start + i];
                const knode = arena.nodes[kid];
                const item = if (knode.is_dynamic) blk: {
                    const rel_off = readUsizeWord(data[head_pos..][0..32]) orelse return error.Fallback;
                    head_pos += 32;
                    if (rel_off < head_total or rel_off > data.len) return error.Fallback;
                    break :blk try nestedDecodeValue(
                        module, arena, kid, data[rel_off..],
                        strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                    );
                } else blk: {
                    const res = try nestedDecodeValue(
                        module, arena, kid, data[head_pos..],
                        strict, checksum_addr, currency_cls, hexbytes_cls, budget, depth + 1,
                    );
                    head_pos += knode.head_size;
                    break :blk res;
                };
                k.za_tuple_set_steal(tup, @intCast(i), item);
            }
            return tup;
        },
    }
}

fn tryAbiDecodeNested(
    module: Object,
    types_obj: Object,
    n: usize,
    t_is_list: bool,
    data: []const u8,
    strict: bool,
    checksum_addr: bool,
    currency_cls: Object,
    hexbytes_cls: Object,
) Object {
    var arena = AbiArena{};
    var roots: [MAX_ABI_FIELDS]u8 = undefined;
    var head_total: usize = 0;
    for (0..n) |i| {
        const tobj = getSeqItem(types_obj, t_is_list, i);
        if (k.za_is_unicode_exact(tobj) == 0) return k.za_return_fallback(module);
        var tsz: py.Py_ssize_t = 0;
        const tptr = py.PyUnicode_AsUTF8AndSize(tobj, &tsz);
        if (tptr == null) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        const root_idx = arena.parse(tptr[0..@intCast(tsz)], 0) orelse return k.za_return_fallback(module);
        roots[i] = root_idx;
        head_total += arena.nodes[root_idx].head_size;
    }
    if (data.len < head_total) return k.za_return_fallback(module);

    var budget = DecodeBudget.init(data.len);
    const out_tup = py.PyTuple_New(@intCast(n));
    if (out_tup == null) return null;

    var head_pos: usize = 0;
    for (0..n) |i| {
        const ridx = roots[i];
        const rnode = arena.nodes[ridx];
        const item = blk: {
            if (rnode.is_dynamic) {
                const rel_off = readUsizeWord(data[head_pos..][0..32]) orelse {
                    py.Py_DecRef(out_tup);
                    return k.za_return_fallback(module);
                };
                head_pos += 32;
                if (rel_off < head_total or rel_off > data.len) {
                    py.Py_DecRef(out_tup);
                    return k.za_return_fallback(module);
                }
                break :blk nestedDecodeValue(
                    module, &arena, ridx, data[rel_off..],
                    strict, checksum_addr, currency_cls, hexbytes_cls, &budget, 0,
                ) catch |err| {
                    py.Py_DecRef(out_tup);
                    return if (err == error.Fallback) k.za_return_fallback(module) else null;
                };
            } else {
                const res = nestedDecodeValue(
                    module, &arena, ridx, data[head_pos..],
                    strict, checksum_addr, currency_cls, hexbytes_cls, &budget, 0,
                ) catch |err| {
                    py.Py_DecRef(out_tup);
                    return if (err == error.Fallback) k.za_return_fallback(module) else null;
                };
                head_pos += rnode.head_size;
                break :blk res;
            }
        };
        k.za_tuple_set_steal(out_tup, @intCast(i), item);
    }
    return out_tup;
}

