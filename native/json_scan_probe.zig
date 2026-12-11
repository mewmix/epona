const builtin = @import("builtin");
const std = @import("std");
const simd = @import("core_simd.zig");

fn find(comptime Unit: type, ptr: [*]const u8, len: usize, strict: c_int) usize {
    const units: [*]const Unit = @ptrCast(@alignCast(ptr));
    const text = units[0..len];
    return if (strict != 0)
        simd.firstByteClass(Unit, text, "\"\\", true)
    else
        simd.firstByteClass(Unit, text, "\"\\", false);
}

fn scan(ptr: [*]const u8, len: usize, kind: c_int, strict: c_int) callconv(.C) usize {
    return switch (kind) {
        1 => find(u8, ptr, len, strict),
        2 => find(u16, ptr, len, strict),
        4 => find(u32, ptr, len, strict),
        else => len,
    };
}

comptime {
    const has_avx2 = builtin.target.cpu.arch == .x86_64 and
        std.Target.x86.featureSetHas(builtin.target.cpu.features, .avx2);
    @export(&scan, .{ .name = if (has_avx2) "epona_scan_avx2" else "epona_scan_baseline", .visibility = .hidden });
}
