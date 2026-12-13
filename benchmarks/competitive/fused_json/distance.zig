// Standalone std.json, same known input and final result as distance.cpp.
const std = @import("std");
pub fn main() !void {
    const a = std.heap.c_allocator;
    const args = try std.process.argsAlloc(a);
    defer std.process.argsFree(a, args);
    const data = try std.fs.cwd().readFileAlloc(a, args[1], 1 << 20);
    defer a.free(data);
    var result: [128]i64 = undefined;
    var first: u64 = 0;
    var timer = try std.time.Timer.start();
    for (0..5) |k| {
        const rows = try std.json.parseFromSlice([]const struct { value: i64 }, a, data, .{ .ignore_unknown_fields = true });
        defer rows.deinit();
        if (rows.value.len != 4096) return error.Size;
        var sum: i64 = 0;
        var square: i64 = 0;
        for (rows.value) |r| {
            if (r.value < -4096 or r.value > 4096) return error.Range;
            sum += r.value;
            square += r.value * r.value;
        }
        for (&result, 0..) |*item, i| {
            const q = @as(i64, @intCast(i)) - 64;
            item.* = square - 2 * q * sum + 4096 * q * q;
        }
        std.mem.doNotOptimizeAway(result);
        if (k == 0) first = timer.read();
    }
    try std.json.stringify(.{ .first_ns = first, .warm_ns = (timer.read() - first) / 4, .output = result }, .{}, std.io.getStdOut().writer());
}
