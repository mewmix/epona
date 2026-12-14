// Single Zig compilation unit aggregating all _epona_core modules.
comptime {
    _ = @import("core_simd.zig");
    _ = @import("kernels.zig");
    _ = @import("schema_engine.zig");
    _ = @import("eth_kernels.zig");
    _ = @import("ir_vm.zig");
    _ = @import("record_loop.zig");
    _ = @import("math_wide.zig");
    _ = @import("text_kernels.zig");
    _ = @import("decimal.zig");
    _ = @import("graph_kernels.zig");
    _ = @import("set_algebra.zig");
    _ = @import("set_gram.zig");
    _ = @import("aggregation.zig");
    _ = @import("ntt.zig");
    _ = @import("scan_relational.zig");
    _ = @import("stats_exact.zig");
    _ = @import("frontier_kernels.zig");
}

