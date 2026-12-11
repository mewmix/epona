//! Exact requested entries of a binary incidence Gram matrix.
const std = @import("std");
const builtin = @import("builtin");
const algebra = @import("set_algebra.zig");
const Pair = algebra.Pair;
const allocator = std.heap.c_allocator;
const max_rows = 1024;
const unrequested = std.math.maxInt(u32);
const auto = 0;
const inverted = 4;
const hybrid = 5;

fn triangular(a: usize, b: usize) usize {
    const hi = @max(a, b);
    return hi * (hi - 1) / 2 + @min(a, b);
}

const Plan = struct {
    cutoff: usize,
    dense_keys: usize,
    estimated_ns: f64,
};

fn asFloat(value: usize) f64 {
    return @floatFromInt(value);
}

fn choose(freq: []const u32, nrows: usize, members: usize, pairs: usize, mode: c_int, best_cost: f64) ?Plan {
    var histogram = [_]usize{0} ** (max_rows + 1);
    for (freq) |value| histogram[value] += 1;
    var best: ?Plan = null;
    const word_cost: f64 = if (builtin.cpu.arch == .aarch64) 0.18 else 0.40;
    const base = 1.6 * asFloat(members) + 1.4 * asFloat(freq.len) +
        2.5 * asFloat(pairs) + 0.25 * asFloat(nrows * (nrows - 1) / 2);
    var low_work: usize = 0;
    var dense_keys: usize = freq.len;
    for (histogram[0 .. nrows + 1], 0..) |keys, f| {
        dense_keys -= keys;
        if (f >= 2) low_work += keys * (f * (f - 1) / 2);
        if (f < 2 or low_work > 20_000_000) continue;
        if (mode == inverted and dense_keys != 0) continue;
        if (mode == hybrid and dense_keys == 0) continue;
        const words = (dense_keys + 127) / 128 * 2;
        if (words * nrows * @sizeOf(u64) > 32 * 1024 * 1024) continue;
        const cost = base + 1.4 * asFloat(low_work) + word_cost * asFloat(words * pairs) +
            0.64 * asFloat(words * nrows);
        if (best == null or cost < best.?.estimated_ns) {
            best = .{ .cutoff = f, .dense_keys = dense_keys, .estimated_ns = cost };
        }
    }
    if (best) |plan| {
        if (mode == auto and plan.estimated_ns * 1.25 >= best_cost) return null;
    }
    return best;
}

fn execute(plan: Plan, freq: []const u32, offsets: []const u32, ids: []const u32, pairs: []const Pair, out: []u32) !void {
    const nrows = offsets.len - 1;
    const cells = try allocator.alloc(u32, nrows * (nrows - 1) / 2);
    defer allocator.free(cells);
    @memset(cells, unrequested);
    for (pairs) |pair| {
        if (pair.a != pair.b) cells[triangular(pair.a, pair.b)] = 0;
    }

    const postings_offsets = try allocator.alloc(u32, freq.len + 1);
    defer allocator.free(postings_offsets);
    const cursors = try allocator.alloc(u32, freq.len);
    defer allocator.free(cursors);
    var length: u32 = 0;
    var dense_id: u32 = 0;
    for (freq, 0..) |key_count, id| {
        postings_offsets[id] = length;
        cursors[id] = length;
        if (key_count > plan.cutoff) {
            cursors[id] = dense_id;
            dense_id += 1;
        } else if (key_count > 1) {
            length += key_count;
        }
    }
    postings_offsets[freq.len] = length;
    const postings = try allocator.alloc(u32, length);
    defer allocator.free(postings);

    const words = (plan.dense_keys + 127) / 128 * 2;
    const dense = try allocator.alloc(u64, nrows * words);
    defer allocator.free(dense);
    @memset(dense, 0);
    for (0..nrows) |row| {
        for (ids[offsets[row]..offsets[row + 1]]) |id| {
            if (freq[id] > plan.cutoff) {
                const bit = cursors[id];
                dense[row * words + bit / 64] |= @as(u64, 1) << @as(u6, @truncate(bit));
            } else if (freq[id] > 1) {
                postings[cursors[id]] = @intCast(row);
                cursors[id] += 1;
            }
        }
    }
    for (postings_offsets[0..freq.len], postings_offsets[1..]) |begin, end| {
        const containing = postings[begin..end];
        for (containing, 0..) |hi, i| {
            if (i == 0) continue;
            const base = @as(usize, hi) * (hi - 1) / 2;
            for (containing[0..i]) |lo| {
                const cell = &cells[base + lo];
                if (cell.* != unrequested) cell.* += 1;
            }
        }
    }
    if (words != 0) {
        algebra.epona_dense_set_batch(dense.ptr, nrows, words, offsets.ptr, pairs.ptr, pairs.len, out.ptr, 0, 1);
    } else {
        @memset(out, 0);
    }
    for (pairs, out) |pair, *result| {
        if (pair.a == pair.b) {
            result.* = offsets[pair.a + 1] - offsets[pair.a];
        } else {
            result.* += cells[triangular(pair.a, pair.b)];
        }
    }
}

// A null output requests inspection. A zero return declines this strategy.
export fn epona_set_gram(ids: [*]const u32, offsets: [*]const u32, nrows: usize, universe: usize, pairs: [*]const Pair, count: usize, out: ?[*]u32, mode: c_int, best_cost: f64) c_int {
    if (nrows < 2 or nrows > max_rows or universe == 0) return 0;
    if (mode == auto and count < @max(512, nrows * 4)) return 0;
    const members = offsets[nrows];
    const freq = allocator.alloc(u32, universe) catch return 0;
    defer allocator.free(freq);
    @memset(freq, 0);
    for (ids[0..members]) |id| freq[id] += 1;
    const plan = choose(freq, nrows, members, count, mode, best_cost) orelse return 0;
    if (out) |values| execute(plan, freq, offsets[0 .. nrows + 1], ids[0..members], pairs[0..count], values[0..count]) catch return 0;
    return if (plan.dense_keys == 0) inverted else hybrid;
}
