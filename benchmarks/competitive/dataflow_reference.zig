//! Standalone comparison for the exact-integer JSON fixture domain.
//! Read JSON from stdin and print the aggregate and count as a JSON array.
const std = @import("std");
const Row = struct { keep: i64, amount: i64 };

pub fn main() !void {
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    const alloc = arena.allocator();
    const text = try std.io.getStdIn().reader().readAllAlloc(alloc, 1024 * 1024 * 1024);
    const rows = try std.json.parseFromSliceLeaky([]Row, alloc, text, .{ .ignore_unknown_fields = true });
    var total: i64 = 0;
    var count: usize = 0;
    for (rows) |row| {
        if (row.keep > 0) {
            total += row.amount * 3 - 1;
            count += 1;
        }
    }
    try std.io.getStdOut().writer().print("[{d},{d}]\n", .{ total, count });
}
