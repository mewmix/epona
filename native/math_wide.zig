//! P1.2 Native-Resident Wide Integer Regions (u256 Montgomery, modpow, modinv,
//! gcd, isqrt) and P1.3 Exact Mathematical Reductions (Faulhaber degree-2/3
//! polynomial range sums and O(log n) 2x2 linear recurrence fast doubling).
//!
//! Strictly Py_LIMITED_API 0x030B0000 compatible across CPython 3.11-3.15.

const std = @import("std");
const k = @import("kernels.zig");
const py = k.py;
const Object = k.Object;

extern fn za_long_to_be32(module: Object, obj: Object, is_signed: c_int, bits: c_uint, out32: [*]u8) c_int;

// =========================================================================
// Exact i256 / u256 Python boxing & unboxing helpers
// =========================================================================

fn boxI256(value: i256) Object {
    if (value >= std.math.minInt(i64) and value <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(value));
    }
    var buf: [66:0]u8 = undefined;
    buf[buf.len] = 0;
    var offset = buf.len;
    var magnitude: u256 = @abs(value);
    while (magnitude != 0) : (magnitude >>= 4) {
        offset -= 1;
        const digit: u4 = @truncate(magnitude);
        buf[offset] = "0123456789abcdef"[digit];
    }
    if (value < 0) {
        offset -= 1;
        buf[offset] = '-';
    }
    return py.PyLong_FromString(@ptrCast(buf[offset.. :0].ptr), null, 16);
}

fn boxU256(module: Object, value: u256) Object {
    if (value <= std.math.maxInt(u64)) {
        return py.PyLong_FromUnsignedLongLong(@intCast(value));
    }
    const l0: u64 = @truncate(value >> 192);
    const l1: u64 = @truncate(value >> 128);
    const l2: u64 = @truncate(value >> 64);
    const l3: u64 = @truncate(value);
    var limbs: [4]u64 = undefined;
    var cnt: usize = 0;
    if (l0 != 0) {
        limbs = .{ l0, l1, l2, l3 };
        cnt = 4;
    } else if (l1 != 0) {
        limbs = .{ l1, l2, l3, 0 };
        cnt = 3;
    } else {
        limbs = .{ l2, l3, 0, 0 };
        cnt = 2;
    }
    return k.za_long_from_limbs(module, &limbs, cnt);
}

fn extractExactU256(module: Object, obj: Object) ?u256 {
    if (k.za_is_long_exact(obj) == 0) return null;
    var be32: [32]u8 = undefined;
    if (za_long_to_be32(module, obj, 0, 256, &be32) != 0) return null;
    return std.mem.readInt(u256, &be32, .big);
}

// =========================================================================
// P1.3: Exact Polynomial Range Summation (Faulhaber degree <= 3 in i256)
// =========================================================================
// Computes:
//   seed + sum_{k=0}^{n-1} (c3*x_k^3 + c2*x_k^2 + c1*x_k + c0)
// where x_k = start + k * step and n = len(range(start, stop, step)).
// Every intermediate arithmetic op uses overflow-checked i256; on overflow or
// step == 0, returns GUARD_FALLBACK so CPython executes exact arbitrary bigints.

inline fn mulI256(a: i256, b: i256) ?i256 {
    const ov = @mulWithOverflow(a, b);
    if (ov[1] != 0) return null;
    return ov[0];
}

inline fn addI256(a: i256, b: i256) ?i256 {
    const ov = @addWithOverflow(a, b);
    if (ov[1] != 0) return null;
    return ov[0];
}

fn rangeCount(start: i64, stop: i64, step: i64) ?u64 {
    if (step == 0) return null;
    const s: i128 = start;
    const e: i128 = stop;
    const d: i128 = step;
    if (d > 0) {
        if (s >= e) return 0;
        const diff: u128 = @intCast(e - s);
        const du: u128 = @intCast(d);
        const cnt = (diff - 1) / du + 1;
        if (cnt > std.math.maxInt(u64)) return null;
        return @intCast(cnt);
    } else {
        if (s <= e) return 0;
        const diff: u128 = @intCast(s - e);
        const du: u128 = @intCast(-d);
        const cnt = (diff - 1) / du + 1;
        if (cnt > std.math.maxInt(u64)) return null;
        return @intCast(cnt);
    }
}

pub fn evalPolyRangeSumI256(
    start: i64,
    stop: i64,
    step: i64,
    seed: i64,
    c3: i64,
    c2: i64,
    c1: i64,
    c0: i64,
) ?i256 {
    const n_u64 = rangeCount(start, stop, step) orelse return null;
    if (n_u64 == 0) return @as(i256, seed);

    const n: i256 = n_u64;
    const s: i256 = start;
    const d: i256 = step;
    const k0: i256 = c0;
    const k1: i256 = c1;
    const k2: i256 = c2;
    const k3: i256 = c3;

    // Power sums S0 = n, S1 = n(n-1)/2, S2 = (n-1)n(2n-1)/6, S3 = S1^2
    const s0: i256 = n;
    const nm1: i256 = n - 1;
    const s1: i256 = @divExact(mulI256(n, nm1) orelse return null, 2);

    var s2: i256 = 0;
    var s3: i256 = 0;
    if (k2 != 0 or k3 != 0) {
        const two_nm1 = addI256(mulI256(2, n) orelse return null, -1) orelse return null;
        // Divide by 6 safely before multiplying by the 3rd factor to preserve headroom:
        // n*(n-1) is always even; one of n, n-1, 2n-1 is always divisible by 3.
        const half_prod = s1; // = n*(n-1)/2
        const prod_div6 = if (@rem(half_prod, 3) == 0)
            mulI256(@divExact(half_prod, 3), two_nm1) orelse return null
        else
            mulI256(half_prod, @divExact(two_nm1, 3)) orelse return null;
        s2 = prod_div6;
    }
    if (k3 != 0) {
        s3 = mulI256(s1, s1) orelse return null;
    }

    const s_sq = mulI256(s, s) orelse return null;
    const s_cu = if (k3 != 0) (mulI256(s_sq, s) orelse return null) else 0;
    const d_sq = mulI256(d, d) orelse return null;
    const d_cu = if (k3 != 0) (mulI256(d_sq, d) orelse return null) else 0;

    // A0 = c0 + c1*s + c2*s^2 + c3*s^3
    var a0 = k0;
    a0 = addI256(a0, mulI256(k1, s) orelse return null) orelse return null;
    a0 = addI256(a0, mulI256(k2, s_sq) orelse return null) orelse return null;
    if (k3 != 0) a0 = addI256(a0, mulI256(k3, s_cu) orelse return null) orelse return null;

    // A1 = d * (c1 + 2*c2*s + 3*c3*s^2)
    var a1_inner = k1;
    a1_inner = addI256(a1_inner, mulI256(mulI256(2, k2) orelse return null, s) orelse return null) orelse return null;
    if (k3 != 0) a1_inner = addI256(a1_inner, mulI256(mulI256(3, k3) orelse return null, s_sq) orelse return null) orelse return null;
    const a1 = mulI256(d, a1_inner) orelse return null;

    // A2 = d^2 * (c2 + 3*c3*s)
    var a2_inner = k2;
    if (k3 != 0) a2_inner = addI256(a2_inner, mulI256(mulI256(3, k3) orelse return null, s) orelse return null) orelse return null;
    const a2 = mulI256(d_sq, a2_inner) orelse return null;

    // A3 = d^3 * c3
    const a3 = if (k3 != 0) (mulI256(d_cu, k3) orelse return null) else 0;

    var total: i256 = seed;
    total = addI256(total, mulI256(a0, s0) orelse return null) orelse return null;
    total = addI256(total, mulI256(a1, s1) orelse return null) orelse return null;
    if (a2 != 0) total = addI256(total, mulI256(a2, s2) orelse return null) orelse return null;
    if (a3 != 0) total = addI256(total, mulI256(a3, s3) orelse return null) orelse return null;
    return total;
}

pub export fn za_try_poly_range_sum(
    module: Object,
    start_o: Object,
    stop_o: Object,
    step_o: Object,
    seed_o: Object,
    c3_o: Object,
    c2_o: Object,
    c1_o: Object,
    c0_o: Object,
) Object {
    const start = k.extractExactI64(start_o) orelse return k.za_return_fallback(module);
    const stop = k.extractExactI64(stop_o) orelse return k.za_return_fallback(module);
    const step = k.extractExactI64(step_o) orelse return k.za_return_fallback(module);
    const seed = k.extractExactI64(seed_o) orelse return k.za_return_fallback(module);
    const c3 = k.extractExactI64(c3_o) orelse return k.za_return_fallback(module);
    const c2 = k.extractExactI64(c2_o) orelse return k.za_return_fallback(module);
    const c1 = k.extractExactI64(c1_o) orelse return k.za_return_fallback(module);
    const c0 = k.extractExactI64(c0_o) orelse return k.za_return_fallback(module);
    const res = evalPolyRangeSumI256(start, stop, step, seed, c3, c2, c1, c0) orelse return k.za_return_fallback(module);
    return boxI256(res);
}

// =========================================================================
// P1.3: O(log n) 2-State Linear Recurrence Fast Doubling
// =========================================================================
// Evaluates:
//   a, b = a0, b0
//   for _ in range(start, stop, step):
//       a, b = b, (p * a + q * b) [% mod_val if has_mod]
//   return b if return_b else a

const Mat2I256 = [4]i256; // [m00, m01, m10, m11]

fn matMulI256(x: Mat2I256, y: Mat2I256) ?Mat2I256 {
    return .{
        addI256(mulI256(x[0], y[0]) orelse return null, mulI256(x[1], y[2]) orelse return null) orelse return null,
        addI256(mulI256(x[0], y[1]) orelse return null, mulI256(x[1], y[3]) orelse return null) orelse return null,
        addI256(mulI256(x[2], y[0]) orelse return null, mulI256(x[3], y[2]) orelse return null) orelse return null,
        addI256(mulI256(x[2], y[1]) orelse return null, mulI256(x[3], y[3]) orelse return null) orelse return null,
    };
}

inline fn pyModI128Pos(v: i128, m: i128) u128 {
    const r = @rem(v, m);
    return @intCast(if (r < 0) r + m else r);
}

const Mat2U128 = [4]u128;

inline fn matMulModU128(x: Mat2U128, y: Mat2U128, m: u128) Mat2U128 {
    // Assumes x[i], y[i] < m <= 2^62 so x[i]*y[j] < 2^124 and sum < 2^125 < u128 max!
    return .{
        (x[0] * y[0] + x[1] * y[2]) % m,
        (x[0] * y[1] + x[1] * y[3]) % m,
        (x[2] * y[0] + x[3] * y[2]) % m,
        (x[2] * y[1] + x[3] * y[3]) % m,
    };
}

pub fn evalLinearRecurrence2(
    start: i64,
    stop: i64,
    step: i64,
    a0: i64,
    b0: i64,
    p: i64,
    q: i64,
    has_mod: bool,
    mod_val: i64,
    return_b: bool,
) ?i256 {
    const n_u64 = rangeCount(start, stop, step) orelse return null;
    if (n_u64 == 0) return if (return_b) @as(i256, b0) else @as(i256, a0);

    if (has_mod) {
        if (mod_val <= 0 or mod_val > (@as(i64, 1) << 61)) return null;
        const m: u128 = @intCast(mod_val);
        const mi: i128 = mod_val;
        const pm = pyModI128Pos(p, mi);
        const qm = pyModI128Pos(q, mi);
        // Perform 1st step explicitly so a0, b0 aren't falsely modded if n == 1 and return_b == false
        const a_cur: i128 = b0;
        const b_cur: i128 = @intCast(pyModI128Pos(@as(i128, p) * @as(i128, a0) + @as(i128, q) * @as(i128, b0), mi));
        if (n_u64 == 1) {
            return if (return_b) @as(i256, b_cur) else @as(i256, a_cur);
        }
        // Step 2: now both states are reduced modulo m for n >= 2
        if (n_u64 == 2) {
            const next_a = b_cur;
            const next_b: i128 = @intCast(pyModI128Pos(@as(i128, p) * a_cur + @as(i128, q) * b_cur, mi));
            return if (return_b) @as(i256, next_b) else @as(i256, next_a);
        }
        // Advance 2 steps so state vector (a2, b2) has both components in [0, m)
        const a2: u128 = @intCast(b_cur);
        const b2: u128 = pyModI128Pos(@as(i128, p) * a_cur + @as(i128, q) * b_cur, mi);
        var exp: u64 = n_u64 - 2;
        var base: Mat2U128 = .{ 0, 1 % m, pm, qm };
        var acc: Mat2U128 = .{ 1 % m, 0, 0, 1 % m };
        while (exp > 0) {
            if ((exp & 1) != 0) acc = matMulModU128(acc, base, m);
            exp >>= 1;
            if (exp > 0) base = matMulModU128(base, base, m);
        }
        const out_u: u128 = if (return_b)
            (acc[2] * a2 + acc[3] * b2) % m
        else
            (acc[0] * a2 + acc[1] * b2) % m;
        return @as(i256, @intCast(out_u));
    } else {
        var exp: u64 = n_u64;
        var base: Mat2I256 = .{ 0, 1, p, q };
        var acc: Mat2I256 = .{ 1, 0, 0, 1 };
        while (exp > 0) {
            if ((exp & 1) != 0) acc = matMulI256(acc, base) orelse return null;
            exp >>= 1;
            if (exp > 0) base = matMulI256(base, base) orelse return null;
        }
        const av: i256 = a0;
        const bv: i256 = b0;
        if (return_b) {
            return addI256(mulI256(acc[2], av) orelse return null, mulI256(acc[3], bv) orelse return null);
        } else {
            return addI256(mulI256(acc[0], av) orelse return null, mulI256(acc[1], bv) orelse return null);
        }
    }
}

pub export fn za_try_linear_recurrence2(
    module: Object,
    start_o: Object,
    stop_o: Object,
    step_o: Object,
    a0_o: Object,
    b0_o: Object,
    p_o: Object,
    q_o: Object,
    mod_o: Object,
    return_b: c_int,
) Object {
    const start = k.extractExactI64(start_o) orelse return k.za_return_fallback(module);
    const stop = k.extractExactI64(stop_o) orelse return k.za_return_fallback(module);
    const step = k.extractExactI64(step_o) orelse return k.za_return_fallback(module);
    const a0 = k.extractExactI64(a0_o) orelse return k.za_return_fallback(module);
    const b0 = k.extractExactI64(b0_o) orelse return k.za_return_fallback(module);
    const p = k.extractExactI64(p_o) orelse return k.za_return_fallback(module);
    const q = k.extractExactI64(q_o) orelse return k.za_return_fallback(module);
    var has_mod = false;
    var mod_val: i64 = 0;
    if (mod_o != null and mod_o != k.za_borrowed_none()) {
        mod_val = k.extractExactI64(mod_o) orelse return k.za_return_fallback(module);
        has_mod = true;
    }
    const res = evalLinearRecurrence2(start, stop, step, a0, b0, p, q, has_mod, mod_val, return_b != 0) orelse return k.za_return_fallback(module);
    return boxI256(res);
}

// =========================================================================
// P1.2: Native-Resident 256-bit Montgomery Modular Arithmetic & Wide Ints
// =========================================================================

pub const Limbs4 = [4]u64; // Little-endian: [0] is LSW, [3] is MSW

inline fn u256ToLimbs(v: u256) Limbs4 {
    return .{
        @truncate(v),
        @truncate(v >> 64),
        @truncate(v >> 128),
        @truncate(v >> 192),
    };
}

inline fn limbsToU256(l: Limbs4) u256 {
    return @as(u256, l[0]) |
        (@as(u256, l[1]) << 64) |
        (@as(u256, l[2]) << 128) |
        (@as(u256, l[3]) << 192);
}

fn computeM0Inv(m0: u64) u64 {
    // Newton-Raphson inverse mod 2^64 (requires m0 odd), then negate.
    var inv: u64 = 1;
    inline for (0..6) |_| {
        inv = inv *% (2 -% m0 *% inv);
    }
    return 0 -% inv;
}

pub const ModRingCtx = extern struct {
    m: Limbs4,
    r2: Limbs4, // 2^512 mod m
    one_mont: Limbs4, // 2^256 mod m
    m0inv: u64,
    m_u256_lo: u64,
    m_u256_1: u64,
    m_u256_2: u64,
    m_u256_hi: u64,
};

fn modRingInit(m_val: u256) ModRingCtx {
    const m_limbs = u256ToLimbs(m_val);
    const m0inv = computeM0Inv(m_limbs[0]);
    // Compute 2^256 mod m and 2^512 mod m by repeated doubling (no wide div!)
    var r: u256 = 1;
    var i: usize = 0;
    while (i < 256) : (i += 1) {
        const sh = @shlWithOverflow(r, 1);
        r = if (sh[1] != 0 or sh[0] >= m_val) sh[0] -% m_val else sh[0];
    }
    const one_mont = r;
    i = 0;
    while (i < 256) : (i += 1) {
        const sh = @shlWithOverflow(r, 1);
        r = if (sh[1] != 0 or sh[0] >= m_val) sh[0] -% m_val else sh[0];
    }
    const r2 = r;
    return .{
        .m = m_limbs,
        .r2 = u256ToLimbs(r2),
        .one_mont = u256ToLimbs(one_mont),
        .m0inv = m0inv,
        .m_u256_lo = m_limbs[0],
        .m_u256_1 = m_limbs[1],
        .m_u256_2 = m_limbs[2],
        .m_u256_hi = m_limbs[3],
    };
}

inline fn montMul(a: Limbs4, b: Limbs4, m: Limbs4, m0inv: u64) Limbs4 {
    var t: [5]u64 = .{ 0, 0, 0, 0, 0 };
    inline for (0..4) |i| {
        var carry: u64 = 0;
        const bi: u128 = b[i];
        inline for (0..4) |j| {
            const prod: u128 = @as(u128, a[j]) * bi + @as(u128, t[j]) + @as(u128, carry);
            t[j] = @truncate(prod);
            carry = @truncate(prod >> 64);
        }
        const s1: u128 = @as(u128, t[4]) + @as(u128, carry);
        t[4] = @truncate(s1);
        const t5: u64 = @truncate(s1 >> 64);

        const u: u64 = t[0] *% m0inv;
        const u128_v: u128 = u;
        const p0: u128 = u128_v * @as(u128, m[0]) + @as(u128, t[0]);
        carry = @truncate(p0 >> 64);
        inline for (1..4) |j| {
            const prod: u128 = u128_v * @as(u128, m[j]) + @as(u128, t[j]) + @as(u128, carry);
            t[j - 1] = @truncate(prod);
            carry = @truncate(prod >> 64);
        }
        const s2: u128 = @as(u128, t[4]) + @as(u128, carry);
        t[3] = @truncate(s2);
        t[4] = t5 + @as(u64, @truncate(s2 >> 64));
    }

    // Conditional subtract m if t >= m
    const res: Limbs4 = .{ t[0], t[1], t[2], t[3] };
    var borrow: u64 = 0;
    var sub: Limbs4 = undefined;
    inline for (0..4) |i| {
        const d1 = @subWithOverflow(res[i], m[i]);
        const d2 = @subWithOverflow(d1[0], borrow);
        sub[i] = d2[0];
        borrow = @as(u64, d1[1]) + @as(u64, d2[1]);
    }
    const need_sub = (t[4] != 0) or (borrow == 0);
    return if (need_sub) sub else res;
}

inline fn toMont(ctx: *const ModRingCtx, v: u256) Limbs4 {
    const m_val = limbsToU256(ctx.m);
    const reduced = if (v >= m_val) v % m_val else v;
    return montMul(u256ToLimbs(reduced), ctx.r2, ctx.m, ctx.m0inv);
}

inline fn fromMont(ctx: *const ModRingCtx, a: Limbs4) u256 {
    const one: Limbs4 = .{ 1, 0, 0, 0 };
    return limbsToU256(montMul(a, one, ctx.m, ctx.m0inv));
}

fn montPow(ctx: *const ModRingCtx, base_mont: Limbs4, exp_in: u256) Limbs4 {
    var acc = ctx.one_mont;
    var base = base_mont;
    var exp = exp_in;
    while (exp != 0) {
        if ((exp & 1) != 0) {
            acc = montMul(acc, base, ctx.m, ctx.m0inv);
        }
        exp >>= 1;
        if (exp != 0) {
            base = montMul(base, base, ctx.m, ctx.m0inv);
        }
    }
    return acc;
}

/// Binary Stein GCD for u256 (zero division!).
pub fn gcdU256(a_in: u256, b_in: u256) u256 {
    var u = a_in;
    var v = b_in;
    if (u == 0) return v;
    if (v == 0) return u;
    const shift = @min(@ctz(u), @ctz(v));
    u >>= @intCast(@ctz(u));
    while (true) {
        v >>= @intCast(@ctz(v));
        if (u > v) {
            const tmp = u;
            u = v;
            v = tmp;
        }
        v -= u;
        if (v == 0) break;
    }
    return u << @intCast(shift);
}

/// Exact integer square root for u256 via binary-seeded Newton's method.
pub fn isqrtU256(n: u256) u256 {
    if (n <= 1) return n;
    // Initial overestimate: 1 << ceil(bit_len / 2)
    const bits: u9 = 256 - @as(u9, @clz(n));
    const half: u8 = @intCast((bits + 1) >> 1);
    var x: u256 = @as(u256, 1) << half;
    while (true) {
        const y = (x + n / x) >> 1;
        if (y >= x) return x;
        x = y;
    }
}

/// Exact modular inverse a^-1 mod m for u256 via binary extended GCD (odd m > 1).
pub fn modInvOddU256(a_in: u256, m: u256) ?u256 {
    if (m <= 1 or (m & 1) == 0) return null;
    const a_red = if (a_in >= m) a_in % m else a_in;
    if (a_red == 0) return null;
    var u = a_red;
    var v = m;
    var x1: u256 = 1;
    var x2: u256 = 0;
    const half_m_plus1 = (m >> 1) + 1; // (m + 1) / 2 since m is odd!
    while (u != 1 and v != 1) {
        while ((u & 1) == 0) {
            u >>= 1;
            if ((x1 & 1) == 0) {
                x1 >>= 1;
            } else {
                x1 = (x1 >> 1) + half_m_plus1;
            }
        }
        while ((v & 1) == 0) {
            v >>= 1;
            if ((x2 & 1) == 0) {
                x2 >>= 1;
            } else {
                x2 = (x2 >> 1) + half_m_plus1;
            }
        }
        if (u >= v) {
            u -= v;
            x1 = if (x1 >= x2) x1 - x2 else x1 + (m - x2);
            if (u == 0) return null;
        } else {
            v -= u;
            x2 = if (x2 >= x1) x2 - x1 else x2 + (m - x1);
            if (v == 0) return null;
        }
    }
    return if (u == 1) x1 else x2;
}

pub const ZaPolyPlan = extern struct {
    lit: [8]i64,
    arg_idx: [8]i8, // 0..7 selects args[idx], -1 selects lit[i]
};

pub export fn za_try_poly_plan(
    module: Object,
    plan: *const ZaPolyPlan,
    args: [*]const Object,
    nargs: py.Py_ssize_t,
) Object {
    var vals: [8]i64 = undefined;
    inline for (0..8) |i| {
        const idx = plan.arg_idx[i];
        if (idx >= 0) {
            if (@as(py.Py_ssize_t, idx) >= nargs) return k.za_return_fallback(module);
            vals[i] = k.extractExactI64(args[@intCast(idx)]) orelse return k.za_return_fallback(module);
        } else {
            vals[i] = plan.lit[i];
        }
    }
    const res = evalPolyRangeSumI256(vals[0], vals[1], vals[2], vals[3], vals[4], vals[5], vals[6], vals[7]) orelse return k.za_return_fallback(module);
    return boxI256(res);
}

pub const ZaRecurrencePlan = extern struct {
    lit: [8]i64, // start, stop, step, a0, b0, p, q, mod
    arg_idx: [8]i8,
    has_mod: u8,
    return_b: u8,
};

pub export fn za_try_recurrence2_plan(
    module: Object,
    plan: *const ZaRecurrencePlan,
    args: [*]const Object,
    nargs: py.Py_ssize_t,
) Object {
    var vals: [8]i64 = undefined;
    const count: usize = if (plan.has_mod != 0) 8 else 7;
    var i: usize = 0;
    while (i < count) : (i += 1) {
        const idx = plan.arg_idx[i];
        if (idx >= 0) {
            if (@as(py.Py_ssize_t, idx) >= nargs) return k.za_return_fallback(module);
            vals[i] = k.extractExactI64(args[@intCast(idx)]) orelse return k.za_return_fallback(module);
        } else {
            vals[i] = plan.lit[i];
        }
    }
    const mod_val: i64 = if (plan.has_mod != 0) vals[7] else 0;
    const res = evalLinearRecurrence2(
        vals[0],
        vals[1],
        vals[2],
        vals[3],
        vals[4],
        vals[5],
        vals[6],
        plan.has_mod != 0,
        mod_val,
        plan.return_b != 0,
    ) orelse return k.za_return_fallback(module);
    return boxI256(res);
}

// =========================================================================
// Exported C-ABI wide integer & native-resident ModRing functions
// =========================================================================

pub export fn za_modring_init(module: Object, m_obj: Object, out_ctx: *ModRingCtx) c_int {
    const m = extractExactU256(module, m_obj) orelse return 0;
    if (m < 3 or (m & 1) == 0) return 0;
    out_ctx.* = modRingInit(m);
    return 1;
}

pub export fn za_try_wide_modpow(module: Object, base_o: Object, exp_o: Object, mod_o: Object) Object {
    const m = extractExactU256(module, mod_o) orelse return k.za_return_fallback(module);
    if (m < 3 or (m & 1) == 0) return k.za_return_fallback(module);
    const b = extractExactU256(module, base_o) orelse return k.za_return_fallback(module);
    const e = extractExactU256(module, exp_o) orelse return k.za_return_fallback(module);
    const ctx = modRingInit(m);
    const res = fromMont(&ctx, montPow(&ctx, toMont(&ctx, b), e));
    return boxU256(module, res);
}

pub export fn za_try_wide_modinv(module: Object, a_o: Object, mod_o: Object) Object {
    const m = extractExactU256(module, mod_o) orelse return k.za_return_fallback(module);
    if (m < 3 or (m & 1) == 0) return k.za_return_fallback(module);
    const a = extractExactU256(module, a_o) orelse return k.za_return_fallback(module);
    const inv = modInvOddU256(a, m) orelse return k.za_return_fallback(module);
    return boxU256(module, inv);
}

pub export fn za_try_wide_gcd(module: Object, a_o: Object, b_o: Object) Object {
    const a = extractExactU256(module, a_o) orelse return k.za_return_fallback(module);
    const b = extractExactU256(module, b_o) orelse return k.za_return_fallback(module);
    return boxU256(module, gcdU256(a, b));
}

pub export fn za_try_wide_isqrt(module: Object, n_o: Object) Object {
    const n = extractExactU256(module, n_o) orelse return k.za_return_fallback(module);
    return boxU256(module, isqrtU256(n));
}

/// Native-resident repeated modular exponentiation chain:
/// x_0 = seed mod m; x_{k+1} = x_k^exp mod m for k = 0..steps-1.
pub export fn za_modring_chain_pow(
    module: Object,
    ctx: *const ModRingCtx,
    seed_o: Object,
    exp_o: Object,
    steps: i64,
) Object {
    if (steps < 0) return k.za_return_fallback(module);
    const seed = extractExactU256(module, seed_o) orelse return k.za_return_fallback(module);
    const exp = extractExactU256(module, exp_o) orelse return k.za_return_fallback(module);
    var cur = toMont(ctx, seed);
    var i: i64 = 0;
    while (i < steps) : (i += 1) {
        cur = montPow(ctx, cur, exp);
    }
    return boxU256(module, fromMont(ctx, cur));
}

/// Native-resident modular power sum: (sum_{b in bases} b^exp) mod m.
pub export fn za_modring_modpow_sum(
    module: Object,
    ctx: *const ModRingCtx,
    bases_o: Object,
    exp_o: Object,
) Object {
    if (k.za_is_list_exact(bases_o) == 0) return k.za_return_fallback(module);
    const exp = extractExactU256(module, exp_o) orelse return k.za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(bases_o));
    const m_val = limbsToU256(ctx.m);
    var acc: u256 = 0;
    var i: usize = 0;
    while (i < n) : (i += 1) {
        const it = k.za_list_get_borrowed(bases_o, @intCast(i));
        if (it == null) return k.za_return_fallback(module);
        const b = extractExactU256(module, it) orelse return k.za_return_fallback(module);
        const p = fromMont(ctx, montPow(ctx, toMont(ctx, b), exp));
        const s = @addWithOverflow(acc, p);
        acc = if (s[1] != 0 or s[0] >= m_val) s[0] -% m_val else s[0];
    }
    return boxU256(module, acc);
}

/// Native-resident Montgomery's trick batch modular inversion:
/// Computes [x^-1 mod m for x in vals] using 3(n-1) Montgomery muls + 1 inversion!
pub export fn za_modring_modinv_batch(
    module: Object,
    ctx: *const ModRingCtx,
    vals_o: Object,
) Object {
    if (k.za_is_list_exact(vals_o) == 0) return k.za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(vals_o));
    if (n == 0) return py.PyList_New(0);

    const alloc = std.heap.c_allocator;
    const mont_vals = alloc.alloc(Limbs4, n) catch return k.memoryError("OOM");
    defer alloc.free(mont_vals);
    const prefix = alloc.alloc(Limbs4, n) catch return k.memoryError("OOM");
    defer alloc.free(prefix);

    const m_val = limbsToU256(ctx.m);
    var acc = ctx.one_mont;
    for (0..n) |i| {
        const it = k.za_list_get_borrowed(vals_o, @intCast(i));
        if (it == null) return k.za_return_fallback(module);
        const v = extractExactU256(module, it) orelse return k.za_return_fallback(module);
        const v_red = if (v >= m_val) v % m_val else v;
        if (v_red == 0) return k.za_return_fallback(module);
        const vm = montMul(u256ToLimbs(v_red), ctx.r2, ctx.m, ctx.m0inv);
        mont_vals[i] = vm;
        acc = montMul(acc, vm, ctx.m, ctx.m0inv);
        prefix[i] = acc;
    }

    const total_std = fromMont(ctx, acc);
    const inv_total_std = modInvOddU256(total_std, m_val) orelse return k.za_return_fallback(module);
    var inv_acc = toMont(ctx, inv_total_std);

    const out = py.PyList_New(@intCast(n));
    if (out == null) return null;

    var idx: usize = n;
    while (idx > 0) {
        idx -= 1;
        const elem_inv_mont = if (idx > 0)
            montMul(inv_acc, prefix[idx - 1], ctx.m, ctx.m0inv)
        else
            inv_acc;
        inv_acc = montMul(inv_acc, mont_vals[idx], ctx.m, ctx.m0inv);
        const boxed = boxU256(module, fromMont(ctx, elem_inv_mont));
        if (boxed == null) {
            py.Py_DecRef(out);
            return null;
        }
        k.za_list_set_steal(out, @intCast(idx), boxed);
    }
    return out;
}

test "math_wide primitives" {
    // Polynomial sum: sum_{i=0}^{99} (2*i^3 - 3*i^2 + 5*i + 7) + 11
    var expected: i256 = 11;
    var i: i64 = 0;
    while (i < 100) : (i += 1) {
        const x: i256 = i;
        expected += 2 * x * x * x - 3 * x * x + 5 * x + 7;
    }
    try std.testing.expectEqual(expected, evalPolyRangeSumI256(0, 100, 1, 11, 2, -3, 5, 7).?);

    // Fibonacci F_50 = 12586269025
    try std.testing.expectEqual(@as(i256, 12586269025), evalLinearRecurrence2(0, 50, 1, 0, 1, 1, 1, false, 0, false).?);

    // Modular Fibonacci F_1000000 mod 1_000_000_007 = 918091266
    try std.testing.expectEqual(@as(i256, 918091266), evalLinearRecurrence2(0, 1_000_000, 1, 0, 1, 1, 1, true, 1_000_000_007, false).?);

    // Montgomery modpow & modinv on secp256k1 prime p = 2^256 - 2^32 - 977
    const secp_p: u256 = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F;
    const ctx = modRingInit(secp_p);
    const a: u256 = 0x123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0;
    const inv = modInvOddU256(a, secp_p).?;
    const prod = fromMont(&ctx, montMul(toMont(&ctx, a), toMont(&ctx, inv), ctx.m, ctx.m0inv));
    try std.testing.expectEqual(@as(u256, 1), prod);
    // Fermat's little theorem: a^(p-2) == a^-1 mod p
    const inv_fermat = fromMont(&ctx, montPow(&ctx, toMont(&ctx, a), secp_p - 2));
    try std.testing.expectEqual(inv, inv_fermat);

    // isqrt & gcd
    const sq: u256 = (@as(u256, 1) << 127) + 123456789;
    try std.testing.expectEqual(sq, isqrtU256(sq * sq));
    try std.testing.expectEqual(sq, isqrtU256(sq * sq + 2 * sq));
    try std.testing.expectEqual(sq - 1, isqrtU256(sq * sq - 1));
    try std.testing.expectEqual(@as(u256, 42), gcdU256(42 * 1000000007, 42 * 998244353));
}
