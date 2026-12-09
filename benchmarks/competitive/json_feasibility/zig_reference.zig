//! Native-only reference. Timing excludes Python object materialization.
const std = @import("std");

pub fn main() !void {
    const alloc = std.heap.page_allocator;
    const args = try std.process.argsAlloc(alloc);
    defer std.process.argsFree(alloc, args);
    if (args.len != 4) return error.MissingArguments;
    const mode = args[1];
    const count = try std.fmt.parseInt(usize, args[2], 10);
    const data = try std.fs.cwd().readFileAlloc(alloc, args[3], 32 * 1024 * 1024);
    defer alloc.free(data);
    var total_bytes: usize = 0;
    if (std.mem.eql(u8, mode, "decode")) {
        const start = std.time.nanoTimestamp();
        for (0..count) |_| {
            const parsed = try std.json.parseFromSlice(std.json.Value, alloc, data, .{});
            std.mem.doNotOptimizeAway(parsed.value);
            total_bytes += data.len;
            parsed.deinit();
        }
        try std.io.getStdOut().writer().print("{{\"wall_ns\":{d},\"bytes\":{d}}}\n", .{ std.time.nanoTimestamp() - start, total_bytes });
    } else {
        const parsed = try std.json.parseFromSlice(std.json.Value, alloc, data, .{});
        defer parsed.deinit();
        if (std.mem.eql(u8, mode, "echo")) {
            try std.json.stringify(parsed.value, .{}, std.io.getStdOut().writer());
            return;
        }
        if (!std.mem.eql(u8, mode, "encode")) return error.InvalidMode;
        const start = std.time.nanoTimestamp();
        for (0..count) |_| {
            const text = try std.json.stringifyAlloc(alloc, parsed.value, .{});
            std.mem.doNotOptimizeAway(text.ptr);
            total_bytes += text.len;
            alloc.free(text);
        }
        try std.io.getStdOut().writer().print("{{\"wall_ns\":{d},\"bytes\":{d}}}\n", .{ std.time.nanoTimestamp() - start, total_bytes });
    }
}
