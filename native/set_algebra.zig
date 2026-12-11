const std = @import("std");
const builtin = @import("builtin");

// Keep the operation values in sync with the bridge in set_batch.h.
const Op = enum(c_int) { intersection, union_count, symmetric_difference, difference, disjoint, subset, superset };
const Pair = extern struct { a: u32, b: u32 };
const WordPair = @Vector(2, u64);
const Bytes = @Vector(16, u8);

fn load(words: []const u64, i: usize) WordPair {
    const ptr: *align(@alignOf(u64)) const WordPair = @ptrCast(&words[i]);
    return ptr.*;
}

fn byteCounts(a: []const u64, b: []const u64, i: usize) Bytes {
    const bits: Bytes = @bitCast(load(a, i) & load(b, i));
    return @intCast(@popCount(bits));
}

fn intersection(a: []const u64, b: []const u64, comptime vector: bool) usize {
    var i: usize = 0;
    var count: usize = 0;
    if (vector and builtin.cpu.arch == .aarch64) {
        // The four byte accumulators receive at most 28 * 8 in total per
        // lane before combining and widening for the horizontal reduction.
        while (i + 8 <= a.len) {
            const end = i + @as(usize, @min((a.len - i) / 8, 7)) * 8;
            var sums: [4]Bytes = @splat(@splat(0));
            while (i < end) : (i += 8) {
                inline for (0..4) |k| sums[k] += byteCounts(a, b, i + k * 2);
            }
            const combined = (sums[0] + sums[1]) + (sums[2] + sums[3]);
            count += @reduce(.Add, @as(@Vector(16, u16), @intCast(combined)));
        }
    } else if (vector) {
        var sum: WordPair = @splat(0);
        while (i + 2 <= a.len) : (i += 2) {
            sum += @as(WordPair, @intCast(@popCount(load(a, i) & load(b, i))));
        }
        count = @intCast(@reduce(.Add, sum));
    }
    for (a[i..], b[i..]) |x, y| count += @popCount(x & y);
    return count;
}

fn testRelation(a: []const u64, b: []const u64, comptime subset: bool) bool {
    var i: usize = 0;
    while (i + 2 <= a.len) : (i += 2) {
        const x = load(a, i);
        const y = load(b, i);
        if (@reduce(.Or, x & if (subset) ~y else y) != 0) return false;
    }
    for (a[i..], b[i..]) |x, y| {
        if (x & (if (subset) ~y else y) != 0) return false;
    }
    return true;
}

pub fn contains(row: []const u64, id: usize) bool {
    return id / 64 < row.len and row[id / 64] & (@as(u64, 1) << @as(u6, @truncate(id))) != 0;
}

pub fn materializeIntersection(dst: []u64, a: []const u64, b: []const u64) void {
    for (dst, a, b) |*word, x, y| word.* = x & y;
}

fn densePair(a: []const u64, b: []const u64, na: usize, nb: usize, comptime op: Op, comptime vector: bool) usize {
    switch (op) {
        .disjoint => return @intFromBool(testRelation(a, b, false)),
        .subset => return @intFromBool(na <= nb and testRelation(a, b, true)),
        .superset => return @intFromBool(na >= nb and testRelation(b, a, true)),
        else => {},
    }
    const common = intersection(a, b, vector);
    return switch (op) {
        .intersection => common,
        .union_count => na + (nb - common),
        .symmetric_difference => (na - common) + (nb - common),
        .difference => na - common,
        else => unreachable,
    };
}

fn denseBatch(rows: []const u64, words: usize, offsets: [*]const u32, pairs: []const Pair, out: []u32, comptime op: Op, comptime vector: bool) void {
    for (pairs, out) |pair, *result| {
        const a = rows[@as(usize, pair.a) * words ..][0..words];
        const b = rows[@as(usize, pair.b) * words ..][0..words];
        result.* = @intCast(densePair(a, b, offsets[pair.a + 1] - offsets[pair.a], offsets[pair.b + 1] - offsets[pair.b], op, vector));
    }
}

export fn epona_dense_set_batch(rows: [*]const u64, row_count: usize, words: usize, offsets: [*]const u32, pairs: [*]const Pair, count: usize, out: [*]u32, operation: c_int, vector: c_int) void {
    const op: Op = @enumFromInt(operation);
    switch (op) {
        inline else => |kind| {
            if (vector != 0) {
                denseBatch(rows[0 .. row_count * words], words, offsets, pairs[0..count], out[0..count], kind, true);
            } else {
                denseBatch(rows[0 .. row_count * words], words, offsets, pairs[0..count], out[0..count], kind, false);
            }
        },
    }
}

test "dense algebra against odd tails" {
    const a = [_]u64{ 5, 0, 0b11 };
    const b = [_]u64{ 6, 0, 0b01 };
    try std.testing.expectEqual(@as(usize, 2), intersection(&a, &b, true));
    try std.testing.expectEqual(@as(usize, 2), intersection(&a, &b, false));
    try std.testing.expectEqual(@as(usize, 5), densePair(&a, &b, 4, 3, .union_count, true));
    try std.testing.expectEqual(@as(usize, 3), densePair(&a, &b, 4, 3, .symmetric_difference, true));
    try std.testing.expectEqual(@as(usize, 2), densePair(&a, &b, 4, 3, .difference, true));
    try std.testing.expect(!testRelation(&a, &b, false));
    try std.testing.expect(!testRelation(&a, &b, true));
    var out: [a.len]u64 = undefined;
    materializeIntersection(&out, &a, &b);
    try std.testing.expectEqualSlices(u64, &.{ 4, 0, 1 }, &out);
    try std.testing.expect(contains(&out, 128));
    try std.testing.expect(!contains(&out, 129));
    try std.testing.expect(!contains(&out, 192));
}

test "dense population accumulation crosses block and lane boundaries" {
    const ones = [_]u64{std.math.maxInt(u64)} ** 1025;
    try std.testing.expectEqual(ones.len * 64, intersection(&ones, &ones, true));
}
