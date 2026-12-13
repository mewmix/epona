const std = @import("std");
const dom = @import("zimdjson").dom;
pub fn main() !void {
    const a = std.heap.c_allocator;
    const args = try std.process.argsAlloc(a);
    defer std.process.argsFree(a,args);
    const data = try std.fs.cwd().readFileAlloc(a,args[1],32*1024*1024);
    defer a.free(data);
    var parser = dom.FullParser(.default).init;
    defer parser.deinit(a);
    const start = std.time.nanoTimestamp();
    for (0..20) |_| {
        const parsed = try parser.parseFromSlice(a,data);
        std.mem.doNotOptimizeAway(parsed);
    }
    try std.io.getStdOut().writer().print("{{\"ns\":{d}}}\n", .{@divTrunc(std.time.nanoTimestamp()-start,20)});
}
