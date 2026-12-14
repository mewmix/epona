const std = @import("std");

/// Exact dyadic sum-of-squared-deviations numerator and sum for finite IEEE-754 f64 arrays.
///
/// For values x_i = s_i * m_i * 2^{e_i}, chooses e0 = min(e_i) over non-zero elements.
/// If max(e_i + bitlen(m_i)) - e0 <= 90 and 1 <= n <= 1_048_576, computes exact:
///   v_i = s_i * (m_i << (e_i - e0))   (|v_i| < 2^90)
///   SX  = sum(v_i)                    (|SX|  < 2^110, fits in i128)
///   SXX = sum(v_i^2)                  (SXX   < 2^200, fits in u256)
///   NUM = n * SXX - SX^2              (0 <= NUM < 2^220, fits in u256)
///
/// Exact mathematical identities:
///   sum((x_i - mean)^2) = NUM / (n * 2^{-2*e0})
///   mean                = SX  / (n * 2^{-e0})
///
/// Returns 1 on exact success, 0 when input requires fallback (NaN/Inf/wide exponent span/size).
pub export fn za_exact_float_ss(
    vals: [*]const f64,
    n: usize,
    out_num_lo: [*]u64,
    out_sx_lo: [*]u64,
    out_sx_neg: *u8,
    out_e0: *i32,
) callconv(.c) c_int {
    if (n == 0 or n > 1_048_576) return 0;

    var has_nonzero = false;
    var e_min: i32 = std.math.maxInt(i32);
    var top_max: i32 = std.math.minInt(i32);

    for (0..n) |i| {
        const b: u64 = @bitCast(vals[i]);
        const exp_bits: u64 = (b >> 52) & 0x7FF;
        if (exp_bits == 0x7FF) return 0; // NaN or Inf
        const abs_bits: u64 = b & 0x7FFF_FFFF_FFFF_FFFF;
        if (abs_bits == 0) continue; // +0.0 or -0.0

        var mant: u64 = b & 0x000F_FFFF_FFFF_FFFF;
        var exp: i32 = undefined;
        if (exp_bits == 0) {
            // Subnormal
            exp = -1074;
        } else {
            mant |= (@as(u64, 1) << 52);
            exp = @as(i32, @intCast(exp_bits)) - 1075;
        }
        const tz: u6 = @intCast(@ctz(mant));
        const m_red: u64 = mant >> tz;
        const e_red: i32 = exp + @as(i32, tz);
        const bitlen: i32 = 64 - @as(i32, @clz(m_red));
        const top: i32 = e_red + bitlen;

        if (!has_nonzero) {
            has_nonzero = true;
            e_min = e_red;
            top_max = top;
        } else {
            if (e_red < e_min) e_min = e_red;
            if (top > top_max) top_max = top;
        }
    }

    if (!has_nonzero) {
        out_num_lo[0] = 0;
        out_num_lo[1] = 0;
        out_num_lo[2] = 0;
        out_num_lo[3] = 0;
        out_sx_lo[0] = 0;
        out_sx_lo[1] = 0;
        out_sx_neg.* = 0;
        out_e0.* = 0;
        return 1;
    }

    if (top_max - e_min > 90) return 0;

    var sx: i128 = 0;
    var sxx: u256 = 0;

    for (0..n) |i| {
        const b: u64 = @bitCast(vals[i]);
        const abs_bits: u64 = b & 0x7FFF_FFFF_FFFF_FFFF;
        if (abs_bits == 0) continue;

        const neg: bool = (b >> 63) != 0;
        const exp_bits: u64 = (b >> 52) & 0x7FF;
        var mant: u64 = b & 0x000F_FFFF_FFFF_FFFF;
        var exp: i32 = undefined;
        if (exp_bits == 0) {
            exp = -1074;
        } else {
            mant |= (@as(u64, 1) << 52);
            exp = @as(i32, @intCast(exp_bits)) - 1075;
        }
        const tz: u6 = @intCast(@ctz(mant));
        const m_red: u64 = mant >> tz;
        const e_red: i32 = exp + @as(i32, tz);
        const shift: u7 = @intCast(e_red - e_min);
        const mag: u128 = @as(u128, m_red) << shift;
        const sv: i128 = if (neg) -@as(i128, @intCast(mag)) else @as(i128, @intCast(mag));
        sx += sv;
        const m256: u256 = @as(u256, mag);
        sxx += m256 * m256;
    }

    const sx_neg: u8 = if (sx < 0) 1 else 0;
    const abs_sx: u128 = if (sx < 0) @intCast(-sx) else @intCast(sx);
    const sx256: u256 = @as(u256, abs_sx);
    const n_sxx: u256 = @as(u256, n) * sxx;
    const sx_sq: u256 = sx256 * sx256;
    const num: u256 = n_sxx - sx_sq;

    out_num_lo[0] = @truncate(num);
    out_num_lo[1] = @truncate(num >> 64);
    out_num_lo[2] = @truncate(num >> 128);
    out_num_lo[3] = @truncate(num >> 192);
    out_sx_lo[0] = @truncate(abs_sx);
    out_sx_lo[1] = @truncate(abs_sx >> 64);
    out_sx_neg.* = sx_neg;
    out_e0.* = e_min;
    return 1;
}

test "exact float ss dyadic identity" {
    const vals = [_]f64{ 1.5, 2.5 };
    var num: [4]u64 = undefined;
    var sx: [2]u64 = undefined;
    var neg: u8 = undefined;
    var e0: i32 = undefined;
    try std.testing.expectEqual(@as(c_int, 1), za_exact_float_ss(&vals, vals.len, &num, &sx, &neg, &e0));
    try std.testing.expectEqual(@as(i32, -1), e0);
    try std.testing.expectEqual(@as(u8, 0), neg);
    try std.testing.expectEqual(@as(u64, 8), sx[0]);
    try std.testing.expectEqual(@as(u64, 4), num[0]);
}

test "exact float ss rejects nan/inf and wide span" {
    const nan_vals = [_]f64{ 1.0, std.math.nan(f64) };
    const wide_vals = [_]f64{ 1e-30, 1e30 };
    var num: [4]u64 = undefined;
    var sx: [2]u64 = undefined;
    var neg: u8 = undefined;
    var e0: i32 = undefined;
    try std.testing.expectEqual(@as(c_int, 0), za_exact_float_ss(&nan_vals, 2, &num, &sx, &neg, &e0));
    try std.testing.expectEqual(@as(c_int, 0), za_exact_float_ss(&wide_vals, 2, &num, &sx, &neg, &e0));
}
