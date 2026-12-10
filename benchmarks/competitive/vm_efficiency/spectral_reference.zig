// Native-only matrix/vector arithmetic for the pinned spectral-norm workload.
// CPython's builtin sum remains outside this translation for bitwise parity.
export fn epona_spectral_norm(out: *[130]f64) void {
    var u: [130]f64 = @splat(1.0);
    var v: [130]f64 = undefined;
    for (0..20) |_| {
        apply(&u, &v, false);
        apply(&v, &u, true);
    }
    out.* = u;
}

fn apply(in: *const [130]f64, out: *[130]f64, comptime transpose: bool) void {
    @setFloatMode(.strict);
    for (out, 0..) |*result, i| {
        var triangular = i * (i + 1) / 2;
        var difference = i + 1;
        var partial: f64 = 0.0;
        for (in, 0..) |sample, j| {
            const denominator: f64 = @floatFromInt(triangular + (if (transpose) j else i) + 1);
            partial += (1.0 / denominator) * sample;
            triangular += difference;
            difference += 1;
        }
        result.* = partial;
    }
}
