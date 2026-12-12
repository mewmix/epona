const std = @import("std");
const builtin = @import("builtin");

// ============================================================================
// SIMD Hex, ASCII, UTF-8, and Byte Processing Primitives
// ============================================================================

/// Find the first matching code unit, or return data.len. The needles are
/// compile-time byte constants even when scanning wide Unicode code units.
pub fn firstByteClass(
    comptime Unit: type,
    data: []const Unit,
    comptime needles: []const u8,
    comptime controls: bool,
) usize {
    const lanes = @min(32 / @sizeOf(Unit), std.simd.suggestVectorLength(Unit) orelse 1);
    var i: usize = 0;
    if (lanes > 1 and builtin.target.cpu.arch.endian() == .little) {
        const Vec = @Vector(lanes, Unit);
        const Pred = @Vector(lanes, bool);
        const Mask = std.meta.Int(.unsigned, lanes);
        const yes: Pred = @splat(true);
        while (data.len - i >= lanes) : (i += lanes) {
            const units: Vec = data[i..][0..lanes].*;
            var matches: Pred = if (controls) units < @as(Vec, @splat(32)) else @splat(false);
            inline for (needles) |needle| {
                matches = @select(bool, units == @as(Vec, @splat(needle)), yes, matches);
            }
            const mask: Mask = @bitCast(matches);
            if (mask != 0) return i + @ctz(mask);
        }
    }
    while (i < data.len) : (i += 1) {
        if (controls and data[i] < 32) return i;
        inline for (needles) |needle| {
            if (data[i] == needle) return i;
        }
    }
    return data.len;
}

pub inline fn strip0x(text: []const u8) []const u8 {
    if (text.len >= 2 and text[0] == '0' and (text[1] == 'x' or text[1] == 'X')) {
        return text[2..];
    }
    return text;
}

pub inline fn nibble(ch: u8) ?u8 {
    return switch (ch) {
        '0'...'9' => ch - '0',
        'A'...'F' => ch - 'A' + 10,
        'a'...'f' => ch - 'a' + 10,
        else => null,
    };
}

/// SIMD 32-char -> 16-byte hex decoder (from ape-zig-research, generalized).
/// Caller guarantees text.len == output.len * 2.
pub fn unhex(text: []const u8, output: []u8) bool {
    std.debug.assert(text.len == output.len * 2);
    const Block = @Vector(32, u8);
    const Half = @Vector(16, u8);
    const Indices = @Vector(16, i32);
    const even: Indices = .{ 0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30 };
    var i: usize = 0;
    while (output.len - i >= 16) : (i += 16) {
        const chars: Block = text[2 * i ..][0..32].*;
        const digits = chars -% @as(Block, @splat('0'));
        const letters = (chars | @as(Block, @splat(32))) -% @as(Block, @splat('a'));
        const values = @select(
            u8,
            digits <= @as(Block, @splat(9)),
            digits,
            letters +| @as(Block, @splat(10)),
        );
        if (@reduce(.Max, values) > 15) return false;
        const high: Half = @shuffle(u8, values, undefined, even);
        const low: Half = @shuffle(u8, values, undefined, even + @as(Indices, @splat(1)));
        output[i..][0..16].* = (high * @as(Half, @splat(16))) | low;
    }
    while (i < output.len) : (i += 1) {
        const hi = nibble(text[2 * i]) orelse return false;
        const lo = nibble(text[2 * i + 1]) orelse return false;
        output[i] = (hi << 4) | lo;
    }
    return true;
}

/// Fast hex encoder: output.len == input.len * 2.
pub fn hexEncode(input: []const u8, output: []u8) void {
    std.debug.assert(output.len == input.len * 2);
    const digits = "0123456789abcdef";
    for (input, 0..) |b, i| {
        output[2 * i] = digits[b >> 4];
        output[2 * i + 1] = digits[b & 0x0f];
    }
}

/// SIMD ASCII check (all bytes < 128).
pub fn isAscii(data: []const u8) bool {
    const Vec = @Vector(32, u8);
    var i: usize = 0;
    while (data.len - i >= 32) : (i += 32) {
        const v: Vec = data[i..][0..32].*;
        if (@reduce(.Or, v) >= 128) return false;
    }
    while (i < data.len) : (i += 1) {
        if (data[i] >= 128) return false;
    }
    return true;
}

/// SIMD byte count.
pub fn countByte(data: []const u8, needle: u8) usize {
    const Vec = @Vector(32, u8);
    const target: Vec = @splat(needle);
    var count: usize = 0;
    var i: usize = 0;
    while (data.len - i >= 32) : (i += 32) {
        const v: Vec = data[i..][0..32].*;
        const eq = v == target;
        const mask: u32 = @bitCast(eq);
        count += @popCount(mask);
    }
    while (i < data.len) : (i += 1) {
        if (data[i] == needle) count += 1;
    }
    return count;
}

/// SIMD XOR of `src` with repeating `key` into `dst`.
pub fn xorRepeating(src: []const u8, key: []const u8, dst: []u8) void {
    std.debug.assert(src.len == dst.len and key.len > 0);
    if (key.len == 1) {
        const Vec = @Vector(32, u8);
        const kv: Vec = @splat(key[0]);
        var i: usize = 0;
        while (src.len - i >= 32) : (i += 32) {
            const sv: Vec = src[i..][0..32].*;
            dst[i..][0..32].* = sv ^ kv;
        }
        while (i < src.len) : (i += 1) dst[i] = src[i] ^ key[0];
        return;
    }
    if (key.len == 4 or key.len == 8 or key.len == 16 or key.len == 32) {
        var kbuf: [32]u8 = undefined;
        for (0..32) |j| kbuf[j] = key[j % key.len];
        const Vec = @Vector(32, u8);
        const kv: Vec = kbuf;
        var i: usize = 0;
        while (src.len - i >= 32) : (i += 32) {
            const sv: Vec = src[i..][0..32].*;
            dst[i..][0..32].* = sv ^ kv;
        }
        while (i < src.len) : (i += 1) dst[i] = src[i] ^ key[i % key.len];
        return;
    }
    var ki: usize = 0;
    for (src, 0..) |b, i| {
        dst[i] = b ^ key[ki];
        ki += 1;
        if (ki == key.len) ki = 0;
    }
}

/// Byte frequency histogram (256 buckets).
pub fn byteFrequency(data: []const u8, counts: *[256]u64) void {
    @memset(counts, 0);
    for (data) |b| {
        counts[b] += 1;
    }
}

// ============================================================================
// Exact Python-Semantic Checked Arithmetic
// ============================================================================

pub inline fn checkedAddI64(a: i64, b: i64) ?i64 {
    const res = @addWithOverflow(a, b);
    if (res[1] != 0) return null;
    return res[0];
}

pub inline fn checkedSubI64(a: i64, b: i64) ?i64 {
    const res = @subWithOverflow(a, b);
    if (res[1] != 0) return null;
    return res[0];
}

pub inline fn checkedMulI64(a: i64, b: i64) ?i64 {
    const res = @mulWithOverflow(a, b);
    if (res[1] != 0) return null;
    return res[0];
}

/// Python `//` (floor division towards -infinity); returns null on div-by-zero or MIN_I64 / -1.
pub inline fn pyFloorDivI64(a: i64, b: i64) ?i64 {
    if (b == 0) return null;
    if (a == std.math.minInt(i64) and b == -1) return null;
    return @divFloor(a, b);
}

/// Python `%` (sign matches divisor); returns null on mod-by-zero.
pub inline fn pyModI64(a: i64, b: i64) ?i64 {
    if (b == 0) return null;
    if (a == std.math.minInt(i64) and b == -1) return 0;
    const r = @rem(a, b);
    if (r != 0 and ((r < 0) != (b < 0))) {
        return r + b;
    }
    return r;
}

// ============================================================================
// Comptime Numeric Reductions & Transforms (Strict Semantic Parity)
// ============================================================================

/// Overflow-checked i64 sum using 128-bit accumulator, returning null if result overflows i64.
pub fn sumI64Checked(xs: []const i64) ?i64 {
    return std.math.cast(i64, sumI64Wide(xs));
}

pub fn sumI64Wide(xs: []const i64) i128 {
    var acc: i128 = 0;
    const Vec = @Vector(4, i64);
    var i: usize = 0;
    while (xs.len - i >= 4) : (i += 4) {
        const v: Vec = xs[i..][0..4].*;
        acc += @as(i128, v[0]) + @as(i128, v[1]) + @as(i128, v[2]) + @as(i128, v[3]);
    }
    while (i < xs.len) : (i += 1) {
        acc += @as(i128, xs[i]);
    }
    return acc;
}

/// Bit-exact left-to-right IEEE-754 f64 sum matching Python's sequential accumulation.
pub fn sumF64Exact(xs: []const f64) f64 {
    var acc: f64 = 0.0;
    for (xs) |x| acc += x;
    return acc;
}

/// Bit-exact left-to-right dot product matching `sum(a*b for a, b in zip(xs, ys))`.
pub fn dotF64Exact(xs: []const f64, ys: []const f64) f64 {
    const n = @min(xs.len, ys.len);
    var acc: f64 = 0.0;
    for (0..n) |i| {
        acc += xs[i] * ys[i];
    }
    return acc;
}

/// Overflow-checked i64 dot product.
pub fn dotI64Checked(xs: []const i64, ys: []const i64) ?i64 {
    const n = @min(xs.len, ys.len);
    var acc: i128 = 0;
    for (0..n) |i| {
        const prod = @as(i128, xs[i]) * @as(i128, ys[i]);
        const next = @addWithOverflow(acc, prod);
        if (next[1] != 0) return null;
        acc = next[0];
    }
    if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) return null;
    return @intCast(acc);
}

// ============================================================================
// Persistent Bounded Thread Pool (Cleanly Deinitialized on Module Unload)
// ============================================================================

const MAX_POOLED_THREADS = 16;
var pool_mutex: std.Thread.Mutex = .{};
var global_pools: [MAX_POOLED_THREADS + 1]std.Thread.Pool = undefined;
var global_pool_ready: [MAX_POOLED_THREADS + 1]bool = .{false} ** (MAX_POOLED_THREADS + 1);

pub fn getThreadPool(n_jobs: usize) !*std.Thread.Pool {
    const capped = @max(2, @min(n_jobs, MAX_POOLED_THREADS));
    pool_mutex.lock();
    defer pool_mutex.unlock();
    if (!global_pool_ready[capped]) {
        try global_pools[capped].init(.{ .allocator = std.heap.c_allocator, .n_jobs = capped });
        global_pool_ready[capped] = true;
    }
    return &global_pools[capped];
}

pub fn deinitAllPools() void {
    pool_mutex.lock();
    defer pool_mutex.unlock();
    for (0..MAX_POOLED_THREADS + 1) |i| {
        if (global_pool_ready[i]) {
            global_pools[i].deinit();
            global_pool_ready[i] = false;
        }
    }
}

test "core_simd primitives" {
    var out: [4]u8 = undefined;
    try std.testing.expect(unhex("deadbeef", &out));
    try std.testing.expectEqualSlices(u8, &.{ 0xde, 0xad, 0xbe, 0xef }, &out);
    try std.testing.expect(isAscii("hello world 0123456789abcdefghijklmnopqrstuvwxyz"));
    try std.testing.expect(!isAscii("hello \xc3\xa9"));
    try std.testing.expectEqual(@as(usize, 4), countByte("abacada", 'a'));
    try std.testing.expectEqual(@as(?i64, -2), pyFloorDivI64(-3, 2));
    try std.testing.expectEqual(@as(?i64, 1), pyModI64(-3, 2));
    try std.testing.expectEqual(@as(?i64, -1), pyModI64(3, -2));
}

test "byte class crosses blocks and preserves wide code units" {
    inline for (.{ u8, u16, u32 }) |Unit| {
        var data: [97]Unit = @splat(if (Unit == u8) 0xa2 else 0x2622);
        for (0..data.len) |i| {
            data[i] = '\\';
            try std.testing.expectEqual(i, firstByteClass(Unit, &data, "\"\\", true));
            data[i] = 1;
            try std.testing.expectEqual(i, firstByteClass(Unit, &data, "\"\\", true));
            try std.testing.expectEqual(data.len, firstByteClass(Unit, &data, "\"\\", false));
            data[i] = if (Unit == u8) 0xa2 else 0x2622;
        }
        try std.testing.expectEqual(data.len, firstByteClass(Unit, &data, "\"\\", true));
    }
}
