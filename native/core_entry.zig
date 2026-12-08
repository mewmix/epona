// Single Zig compilation unit aggregating all _zigaccel_core modules.
comptime {
    _ = @import("core_simd.zig");
    _ = @import("kernels.zig");
    _ = @import("schema_engine.zig");
}
