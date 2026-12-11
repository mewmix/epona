const std = @import("std");
const builtin = @import("builtin");

// Keep the operation values in sync with the bridge in set_batch.h.
const Op = enum(c_int) { intersection, union_count, symmetric_difference, difference, disjoint, subset, superset };
pub const Pair = extern struct { a: u32, b: u32 };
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

pub fn unionInto(dst: []u64, source: []const u64) void {
    for (dst, source) |*word, bits| word.* |= bits;
}

pub fn cardinality(row: []const u64) usize {
    return intersection(row, row, true);
}

fn gallop(row: []const u32, start: usize, target: u32) usize {
    if (row[start] >= target) return start;
    var stride: usize = 1;
    while (stride < row.len - start and row[start + stride] < target) stride *= 2;
    var lo = start + stride / 2 + 1;
    var hi = @min(row.len, start + stride);
    while (lo < hi) {
        const middle = lo + (hi - lo) / 2;
        if (row[middle] < target) lo = middle + 1 else hi = middle;
    }
    return lo;
}

pub fn sparseIntersection(a: []const u32, b: []const u32, comptime stop: bool) usize {
    if (a.len > b.len) return sparseIntersection(b, a, stop);
    if (a.len == 0 or a[a.len - 1] < b[0] or b[b.len - 1] < a[0]) return 0;
    var i: usize = 0;
    var j: usize = 0;
    var count: usize = 0;
    const use_gallop = b.len / a.len >= 8;
    while (i < a.len and j < b.len) {
        const value = a[i];
        if (use_gallop) j = gallop(b, j, value);
        if (j == b.len) break;
        if (value == b[j]) {
            if (stop) return 1;
            count += 1;
            i += 1;
            j += 1;
        } else if (value < b[j]) {
            i += 1;
        } else {
            j += 1;
        }
    }
    return count;
}

fn mixedIntersection(ids: []const u32, bits: []const u64, comptime stop: bool) usize {
    var count: usize = 0;
    for (ids) |id| {
        if (contains(bits, id)) {
            if (stop) return 1;
            count += 1;
        }
    }
    return count;
}

fn fromIntersection(na: usize, nb: usize, common: usize, comptime op: Op) usize {
    return switch (op) {
        .intersection => common,
        .union_count => na + (nb - common),
        .symmetric_difference => (na - common) + (nb - common),
        .difference => na - common,
        .disjoint => @intFromBool(common == 0),
        .subset => @intFromBool(common == na),
        .superset => @intFromBool(common == nb),
    };
}

fn densePair(a: []const u64, b: []const u64, na: usize, nb: usize, comptime op: Op, comptime vector: bool) usize {
    switch (op) {
        .disjoint => return @intFromBool(testRelation(a, b, false)),
        .subset => return @intFromBool(na <= nb and testRelation(a, b, true)),
        .superset => return @intFromBool(na >= nb and testRelation(b, a, true)),
        else => {},
    }
    return fromIntersection(na, nb, intersection(a, b, vector), op);
}

fn denseBatch(rows: []const u64, words: usize, offsets: [*]const u32, pairs: []const Pair, out: []u32, comptime op: Op, comptime vector: bool) void {
    for (pairs, out) |pair, *result| {
        const a = rows[@as(usize, pair.a) * words ..][0..words];
        const b = rows[@as(usize, pair.b) * words ..][0..words];
        result.* = @intCast(densePair(a, b, offsets[pair.a + 1] - offsets[pair.a], offsets[pair.b + 1] - offsets[pair.b], op, vector));
    }
}

pub export fn epona_dense_set_batch(rows: [*]const u64, row_count: usize, words: usize, offsets: [*]const u32, pairs: [*]const Pair, count: usize, out: [*]u32, operation: c_int, vector: c_int) void {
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

const sparse_row = std.math.maxInt(u32);

export fn epona_sort_set_rows(ids: [*]u32, offsets: [*]const u32, dense_index: [*]const u32, rows: usize) void {
    for (0..rows) |i| {
        if (dense_index[i] != sparse_row) continue;
        std.mem.sort(u32, ids[offsets[i]..offsets[i + 1]], {}, comptime std.sort.asc(u32));
    }
}

fn adaptivePair(ids: [*]const u32, offsets: [*]const u32, dense: [*]const u64, words: usize, dense_index: [*]const u32, pair: Pair, comptime op: Op) usize {
    const a = ids[offsets[pair.a]..offsets[pair.a + 1]];
    const b = ids[offsets[pair.b]..offsets[pair.b + 1]];
    const da = dense_index[pair.a];
    const db = dense_index[pair.b];
    if (da != sparse_row and db != sparse_row) {
        return densePair(dense[@as(usize, da) * words ..][0..words], dense[@as(usize, db) * words ..][0..words], a.len, b.len, op, true);
    }
    if ((op == .subset and a.len > b.len) or (op == .superset and b.len > a.len)) return 0;
    const common = if (da != sparse_row)
        mixedIntersection(b, dense[@as(usize, da) * words ..][0..words], op == .disjoint)
    else if (db != sparse_row)
        mixedIntersection(a, dense[@as(usize, db) * words ..][0..words], op == .disjoint)
    else
        sparseIntersection(a, b, op == .disjoint);
    return fromIntersection(a.len, b.len, common, op);
}

export fn epona_adaptive_set_batch(ids: [*]const u32, offsets: [*]const u32, dense: [*]const u64, words: usize, dense_index: [*]const u32, pairs: [*]const Pair, count: usize, out: [*]u32, operation: c_int) void {
    const op: Op = @enumFromInt(operation);
    switch (op) {
        inline else => |kind| {
            for (pairs[0..count], out[0..count]) |pair, *result| {
                result.* = @intCast(adaptivePair(ids, offsets, dense, words, dense_index, pair, kind));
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
