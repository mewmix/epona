//! Native-only reference. Timing excludes Python object materialization.
const std = @import("std");

fn cpuNs(usage: std.posix.rusage) i128 {
    return (@as(i128, usage.utime.sec) + usage.stime.sec) * 1_000_000_000 +
        (@as(i128, usage.utime.usec) + usage.stime.usec) * 1_000;
}

fn report(start: i128, cpu: i128, first: i128, bytes: usize) !void {
    const usage = std.posix.getrusage(std.posix.rusage.SELF);
    try std.io.getStdOut().writer().print(
        "{{\"wall_ns\":{d},\"cpu_ns\":{d},\"first_ns\":{d},\"bytes\":{d},\"peak_rss_kib\":{d}}}\n",
        .{ std.time.nanoTimestamp() - start, cpuNs(usage) - cpu, first, bytes, usage.maxrss },
    );
}

pub fn main() !void {
    const alloc = std.heap.c_allocator;
    const args = try std.process.argsAlloc(alloc);
    defer std.process.argsFree(alloc, args);
    if (args.len != 4) return error.MissingArguments;
    const mode = args[1];
    const count = try std.fmt.parseInt(usize, args[2], 10);
    if (count == 0) return error.InvalidCount;
    const data = try std.fs.cwd().readFileAlloc(alloc, args[3], 32 * 1024 * 1024);
    defer alloc.free(data);
    var total_bytes: usize = 0;
    if (std.mem.eql(u8, mode, "decode")) {
        const cpu = cpuNs(std.posix.getrusage(std.posix.rusage.SELF));
        const start = std.time.nanoTimestamp();
        var first: i128 = 0;
        for (0..count) |i| {
            const parsed = try std.json.parseFromSlice(std.json.Value, alloc, data, .{});
            std.mem.doNotOptimizeAway(parsed.value);
            total_bytes += data.len;
            parsed.deinit();
            if (i == 0) first = std.time.nanoTimestamp() - start;
        }
        try report(start, cpu, first, total_bytes);
    } else {
        const parsed = try std.json.parseFromSlice(std.json.Value, alloc, data, .{});
        defer parsed.deinit();
        if (std.mem.eql(u8, mode, "echo")) {
            try std.json.stringify(parsed.value, .{}, std.io.getStdOut().writer());
            return;
        }
        if (!std.mem.eql(u8, mode, "encode")) return error.InvalidMode;
        const cpu = cpuNs(std.posix.getrusage(std.posix.rusage.SELF));
        const start = std.time.nanoTimestamp();
        var first: i128 = 0;
        for (0..count) |i| {
            const text = try std.json.stringifyAlloc(alloc, parsed.value, .{});
            std.mem.doNotOptimizeAway(text.ptr);
            total_bytes += text.len;
            alloc.free(text);
            if (i == 0) first = std.time.nanoTimestamp() - start;
        }
        try report(start, cpu, first, total_bytes);
    }
}
