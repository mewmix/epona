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
};
const Op = enum(c_int) { eq, lt, le, gt, ge, window, product, add };
const scalar = 4;

const Row = struct {
    key: i64,
    sum: i128,

    fn less(_: void, a: Row, b: Row) bool {
        return a.key < b.key;
    }
};

fn prefix(rows: []const Row, key: i64, inclusive: bool) i128 {
    var lo: usize = 0;
    var hi = rows.len;
    while (lo < hi) {
        const mid = (lo + hi) / 2;
        if (rows[mid].key < key or (inclusive and rows[mid].key == key))
            lo = mid + 1
        else
            hi = mid;
    }
    return if (lo == 0) 0 else rows[lo - 1].sum;
}

export fn za_aggregate(module: k.Object, a: *const Batch, operation: c_int, flags: c_int) k.Object {
    const op: Op = @enumFromInt(operation);
    const values = a.values[0..a.n];
    const queries = a.queries[0..a.m];
    var groups: []i128 = &.{};
    var rows: []Row = &.{};
    defer alloc.free(groups);
    defer alloc.free(rows);
    var total: i128 = 0;
    switch (op) {
        .product, .add => {
            total = simd.sumI64Wide(values);
            if (flags & scalar != 0) {
                const other: i256 = simd.sumI64Wide(queries);
                return k.boxRangeSum(if (op == .product) total * other else @as(i256, total) * a.m + other * a.n);
            }
        },
        .eq => {
            groups = alloc.alloc(i128, a.groups) catch return k.za_return_fallback(module);
            @memset(groups, 0);
            for (values, 0..) |v, i| groups[@intCast(a.keys[i])] += v;
        },
        else => {
            rows = alloc.alloc(Row, a.n) catch return k.za_return_fallback(module);
            for (values, 0..) |v, i| rows[i] = .{ .key = a.keys[i], .sum = v };
            std.mem.sortUnstable(Row, rows, {}, Row.less);
            for (rows) |*row| {
                total += row.sum;
                row.sum = total;
            }
        },
    }

    const output = k.py.PyList_New(@intCast(a.m));
    if (output == null) return null;
    for (queries, 0..) |q, i| {
        const value: i256 = switch (op) {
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
