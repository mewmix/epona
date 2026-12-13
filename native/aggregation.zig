//! Exact factorized sums over an invocation-local, validated snapshot.
const std = @import("std");
const k = @import("kernels.zig");
const simd = @import("core_simd.zig");
const alloc = std.heap.c_allocator;

// Mirror native/aggregate.h. The hook bounds n + m by 2^18 and all inputs
// by signed 64 bits. Prefixes and grouped sums fit in i128. Even the sum of
// n*m products has magnitude at most 2^162, so i256 suffices throughout.
const Batch = extern struct {
    n: usize,
    m: usize,
    groups: usize,
    keys: [*]const i64,
    values: [*]const i64,
    queries: [*]const i64,
    upper: [*]const i64,
    fold: ?*const fn (*Batch, usize) callconv(.c) void,
    first: [4]u64,
    second: [4]u64,
    squares: c_int,
    streaming: c_int,
};
const Op = enum(c_int) { eq, lt, le, gt, ge, window, product, add, quadratic, piece, vector, distance, inversions, overlap, group, semi, anti };
const scalar = 4;

const Row = struct {
    key: i64,
    sum: i128,

    fn less(_: void, a: Row, b: Row) bool {
        return a.key < b.key;
    }
};

fn boundary(rows: []const Row, key: i128, inclusive: bool) usize {
    var lo: usize = 0;
    var hi = rows.len;
    while (lo < hi) {
        const mid = (lo + hi) / 2;
        if (rows[mid].key < key or (inclusive and rows[mid].key == key))
            lo = mid + 1
        else
            hi = mid;
    }
    return lo;
}

fn prefix(rows: []const Row, key: i64, inclusive: bool) i128 {
    const lo = boundary(rows, key, inclusive);
    return if (lo == 0) 0 else rows[lo - 1].sum;
}

// After summing over v, the remaining expression is a polynomial in q.
// Each of six terms has at most one i64 coefficient, two i64 factors
// and n*m <= 2^34 repetitions. Even their absolute sum fits in i256.
const Projection = struct {
    constant: i256,
    linear: i256,
    square: i256,

    fn project(values: []const i64, c: *const [6]i64) Projection {
        const n: i256 = values.len;
        const sum: i256 = simd.sumI64Wide(values);
        var squares: i256 = 0;
        if (c[3] != 0) {
            for (values) |v| squares += @as(i128, v) * v;
        }
        return from(n, sum, squares, c);
    }

    fn from(n: i256, sum: i256, squares: i256, c: *const [6]i64) Projection {
        // Basis: 1, v, q, v*v, v*q, q*q.
        return .{
            .constant = c[0] * n + c[1] * sum + c[3] * squares,
            .linear = c[2] * n + c[4] * sum,
            .square = c[5] * n,
        };
    }

    fn at(self: Projection, q: i64) i256 {
        return (self.square * q + self.linear) * q + self.constant;
    }
};

const Moments = struct {
    mass: i256 = 0,
    first: i256 = 0,
    second: i256 = 0,

    fn add(self: *Moments, v: i64, weight: i64, squares: bool) void {
        const term = @as(i128, v) * weight;
        self.mass += weight;
        self.first += term;
        if (squares) self.second += @as(i256, term) * v;
    }

    fn between(self: Moments, start: Moments, c: *const [6]i64) Projection {
        return Projection.from(self.mass - start.mass, self.first - start.first, self.second - start.second, c);
    }
};

// Inclusive integer cuts in v-q. A repeated cut represents an empty piece.
fn partition(rows: []const Row, stats: []const Moments, c: [*]const i64, q: i64) i256 {
    const a = boundary(rows, @as(i128, q) + c[0], true);
    const b = if (c[0] == c[1]) a else boundary(rows, @as(i128, q) + c[1], true);
    return stats[a].between(stats[0], c[2..8]).at(q) +
        stats[b].between(stats[a], c[8..14]).at(q) +
        stats[rows.len].between(stats[b], c[14..20]).at(q);
}

// The sorted keys supply coordinate compression. The Fenwick tree stores
// multiplicities of already visited positions, preserving original order.
fn inversions(rows: []Row, values: []const i64) i128 {
    for (rows) |*row| row.sum = 0;
    var result: i128 = 0;
    for (values, 0..) |value, i| {
        const rank = boundary(rows, value, true);
        result += i;
        var j = rank;
        while (j > 0) : (j &= j - 1) result -= rows[j - 1].sum;
        j = rank;
        while (j <= rows.len) : (j += j & (0 -% j)) rows[j - 1].sum += 1;
    }
    return result;
}

// A producer can flush a cache-sized tile while it still owns the tape.
// Each tile contributes once. The row-count and i64 bounds above still apply.
export fn za_fold_column(a: *Batch, count: usize) void {
    const values = a.values[0..count];
    var sum: i256 = @bitCast(a.first);
    sum += simd.sumI64Wide(values);
    a.first = @bitCast(sum);
    if (a.squares != 0) {
        var squares: i256 = @bitCast(a.second);
        for (values) |v| squares += @as(i128, v) * v;
        a.second = @bitCast(squares);
    }
}

export fn za_aggregate(module: k.Object, a: *const Batch, operation: c_int, flags: c_int, coeffs: [*]const i64) k.Object {
    const op: Op = @enumFromInt(operation);
    const values = a.values[0..if (a.streaming != 0) 0 else a.n];
    const queries = a.queries[0..a.m];
    var groups: []i128 = &.{};
    var rows: []Row = &.{};
    var ends: []Row = &.{};
    defer alloc.free(ends);
    var stats: []Moments = &.{};
    defer alloc.free(stats);
    defer alloc.free(groups);
    defer alloc.free(rows);
    var total: i128 = 0;
    var projection: Projection = undefined;
    var second: Projection = undefined;
    const weighted = flags & (1 | 8) != 0;
    switch (op) {
        .vector => {
            projection = Projection.project(a.keys[0..a.n], coeffs[0..6]);
            second = Projection.project(values, coeffs[6..12]);
        },
        .quadratic => {
            if (a.streaming != 0) {
                projection = Projection.from(a.n, @bitCast(a.first), @bitCast(a.second), coeffs[0..6]);
            } else if (weighted) {
                var stats_all: Moments = .{};
                for (values, 0..) |w, i| stats_all.add(a.keys[i], w, coeffs[3] != 0);
                projection = stats_all.between(.{}, coeffs[0..6]);
            } else projection = Projection.project(values, coeffs[0..6]);
            if (flags & scalar != 0) {
                var result: i256 = 0;
                for (queries) |q| result += projection.at(q);
                return k.boxRangeSum(result);
            }
        },
        .product, .add => {
            total = simd.sumI64Wide(values);
            if (flags & scalar != 0) {
                const other: i256 = simd.sumI64Wide(queries);
                return k.boxRangeSum(if (op == .product) total * other else @as(i256, total) * a.m + other * a.n);
            }
        },
        .group => {
            stats = alloc.alloc(Moments, a.groups) catch return k.za_return_fallback(module);
            @memset(stats, .{});
            for (values, 0..) |v, i| stats[@intCast(a.keys[i])].add(v, 1, coeffs[3] != 0);
        },
        .semi, .anti, .eq => {
            groups = alloc.alloc(i128, a.groups) catch return k.za_return_fallback(module);
            @memset(groups, 0);
            for (values, 0..) |v, i| groups[@intCast(a.keys[i])] += v;
            if (op != .eq) {
                var count: i128 = 0;
                for (queries) |q| count += @intFromBool((groups[@intCast(q)] != 0) == (op == .semi));
                return k.boxRangeSum(count);
            }
        },
        else => {
            rows = alloc.alloc(Row, a.n) catch return k.za_return_fallback(module);
            for (values, 0..) |v, i| rows[i] = .{ .key = a.keys[i], .sum = v };
            std.mem.sortUnstable(Row, rows, {}, Row.less);
            if (op == .distance) {
                var sum: i128 = 0;
                for (rows, 0..) |row, i| sum += (@as(i128, i) * 2 + 1 - a.n) * row.key;
                return k.boxRangeSum(sum);
            }
            if (op == .inversions) return k.boxRangeSum(inversions(rows, a.keys[0..a.n]));
            if (op == .overlap) {
                ends = alloc.alloc(Row, a.n) catch return k.za_return_fallback(module);
                for (values, 0..) |v, i| ends[i] = .{ .key = a.keys[a.n + i], .sum = v };
                std.mem.sortUnstable(Row, ends, {}, Row.less);
                var ended: i128 = 0;
                for (ends) |*row| {
                    ended += row.sum;
                    row.sum = ended;
                }
            }
            if (op == .piece) {
                stats = alloc.alloc(Moments, rows.len + 1) catch return k.za_return_fallback(module);
                stats[0] = .{};
                const squares = coeffs[5] != 0 or coeffs[11] != 0 or coeffs[17] != 0;
                for (rows, 0..) |row, i| {
                    stats[i + 1] = stats[i];
                    stats[i + 1].add(row.key, if (weighted) @intCast(row.sum) else 1, squares);
                }
                if (flags & scalar != 0) {
                    var result: i256 = 0;
                    for (queries) |q| result += partition(rows, stats, coeffs, q);
                    return k.boxRangeSum(result);
                }
            } else for (rows) |*row| {
                total += row.sum;
                row.sum = total;
            }
        },
    }

    const output = k.py.PyList_New(@intCast(a.m));
    if (output == null) return null;
    for (queries, 0..) |q, i| {
        const value: i256 = switch (op) {
            .distance, .inversions, .semi, .anti => unreachable,
            .group => stats[@intCast(q)].between(.{}, coeffs[0..6]).at(a.upper[i]),
            .overlap => prefix(rows, a.upper[i], true) - prefix(ends, q, false),
            .vector => projection.at(q) + second.at(a.upper[i]),
            .quadratic => projection.at(q),
            .piece => partition(rows, stats, coeffs, q),
            .eq => groups[@intCast(q)],
            .lt, .le => prefix(rows, q, op == .le),
            .gt, .ge => total - prefix(rows, q, op == .gt),
            .window => if (q >= a.upper[i]) 0 else prefix(rows, a.upper[i], false) - prefix(rows, q, false),
            .product => @as(i256, total) * q,
            .add => total + @as(i128, q) * a.n,
        };
        const item = k.boxRangeSum(value);
        if (item == null) {
            k.py.Py_DecRef(output);
            return null;
        }
        k.za_list_set_steal(output, @intCast(i), item);
    }
    return output;
}
