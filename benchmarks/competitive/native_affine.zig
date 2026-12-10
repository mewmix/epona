// Timed Category C on native scalars. Uses the same domain as scale-N positive
// stride cases with i128 result, and excludes parsing, Python boxing and startup.
const std = @import("std");

noinline fn affineSum(count: u64, scale: i64, bias: i64, seed: i64) i128 {
    if (count == 0) return seed;
    const n: i128 = count;
    return seed + @divExact(n * (n - 1), 2) * scale + n * bias;
}

pub fn main() !void {
    const argv = try std.process.argsAlloc(std.heap.page_allocator);
    defer std.process.argsFree(std.heap.page_allocator, argv);
    if (argv.len != 3) return error.ExpectedCountAndIterations;
    const count = try std.fmt.parseInt(u32, argv[1], 10);
    const iterations = try std.fmt.parseInt(u32, argv[2], 10);
    if (iterations == 0) return error.EmptyMeasurement;
    var checksum: i128 = 0;
    var timer = try std.time.Timer.start();
    for (0..iterations) |i| {
        const n = @as(u64, count) + (i & 1);
        std.mem.doNotOptimizeAway(&n);
        const value = affineSum(n, 7, -19, 42);
        std.mem.doNotOptimizeAway(value);
        checksum += value;
    }
    const ns = timer.read();
    try std.io.getStdOut().writer().print(
        "{{\"calls\":{d},\"elapsed_ns\":{d},\"checksum\":\"{d}\"}}\n",
        .{ iterations, ns, checksum },
    );
}
