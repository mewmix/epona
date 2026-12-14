//! Exact integer convolution & cross-correlation engine for Epona.
//!
//! Features:
//! - Six NTT-friendly primes < 2^30 (all supporting N <= 2^23, product ~177 bits)
//! - Six benchmarkable NTT variants: scalar `% P` (port of ntt_control.c),
//!   Barrett radix-2, Montgomery radix-2, Shoup radix-2, Shoup radix-4,
//!   and Shoup radix-4 SIMD (`@Vector(4, u32)` / `@Vector(8, u32)`)
//! - DIF forward + DIT inverse (zero bit-reversal permutation) with cached twiddles
//! - Exact 1..6-prime Garner CRT reconstruction with proven signed/unsigned bounds
//! - Exact Direct (dense + sparse-aware), Karatsuba, Kronecker substitution,
//!   Multi-prime NTT, and Overlap-Add NTT
//! - Unequal lengths, signed coefficients, arbitrary output lengths, cyclic mode,
//!   and cross-correlation
//! - Adaptive algorithm selection from operand length, width, density, and skew

const std = @import("std");
const alloc = std.heap.c_allocator;

pub const NttVariant = enum(u8) {
    scalar_mod = 0,
    barrett_r2 = 1,
    montgomery_r2 = 2,
    shoup_r2 = 3,
    shoup_r4 = 4,
    shoup_r4_simd = 5,
};

pub const ConvAlgo = enum(u8) {
    auto = 0,
    direct = 1,
    karatsuba = 2,
    kronecker = 3,
    ntt = 4,
    ntt_overlap_add = 5,
};

pub const ConvMode = enum(u8) {
    linear = 0, // out[i + j] += a[i] * b[j]
    correlate = 1, // out[i + (nb - 1 - j)] += a[i] * b[j] (full cross-correlation)
    cyclic = 2, // out[(i + j) % out_len] += a[i] * b[j]
};

pub const PrimeSpec = struct {
    p: u32,
    p2: u32,
    g: u32,
    max_log2: u5,
    // Barrett: floor(2^64 / p)
    barrett_mu: u64,
    // Montgomery (R = 2^32): inv = -p^-1 mod 2^32, r2 = 2^64 mod p
    mont_inv: u32,
    mont_r2: u32,
    // Quarter-turn roots of unity: img^2 = -1 mod p, iimg = -img = img^-1 mod p
    img: u32,
    img_shoup: u32,
    iimg: u32,
    iimg_shoup: u32,
};

fn modPowConst(base_in: u64, exp_in: u64, mod: u64) u32 {
    var result: u64 = 1;
    var base: u64 = base_in % mod;
    var exp: u64 = exp_in;
    while (exp > 0) : (exp >>= 1) {
        if ((exp & 1) != 0) result = (result * base) % mod;
        base = (base * base) % mod;
    }
    return @intCast(result);
}

fn shoupPrecomp(w: u32, p: u32) u32 {
    return @intCast((@as(u64, w) << 32) / p);
}

fn makePrime(comptime p: u32, comptime g: u32, comptime max_log2: u5) PrimeSpec {
    @setEvalBranchQuota(10000);
    // Compute -p^-1 mod 2^32 via Newton's method
    var inv: u32 = 1;
    inline for (0..5) |_| {
        inv = inv *% (2 -% p *% inv);
    }
    const neg_inv: u32 = 0 -% inv;
    const r2: u32 = @intCast((@as(u128, 1) << 64) % p);
    const mu: u64 = @intCast((@as(u128, 1) << 64) / p);
    const img: u32 = modPowConst(g, (p - 1) / 4, p);
    const iimg: u32 = p - img;
    return .{
        .p = p,
        .p2 = p * 2,
        .g = g,
        .max_log2 = max_log2,
        .barrett_mu = mu,
        .mont_inv = neg_inv,
        .mont_r2 = r2,
        .img = img,
        .img_shoup = shoupPrecomp(img, p),
        .iimg = iimg,
        .iimg_shoup = shoupPrecomp(iimg, p),
    };
}

// Six NTT-friendly primes < 2^30 (so 4*p < 2^32), all divisible by 2^23.
pub const PRIMES = [_]PrimeSpec{
    makePrime(998_244_353, 3, 23), // 119 * 2^23 + 1 (~29.90 bits)
    makePrime(897_581_057, 3, 23), // 107 * 2^23 + 1 (~29.74 bits)
    makePrime(880_803_841, 26, 23), // 105 * 2^23 + 1 (~29.71 bits)
    makePrime(754_974_721, 11, 24), // 45 * 2^24 + 1 (~29.49 bits)
    makePrime(645_922_817, 3, 23), // 77 * 2^23 + 1 (~29.27 bits)
    makePrime(469_762_049, 3, 26), // 7 * 2^26 + 1 (~28.81 bits)
};

pub const NUM_PRIMES = PRIMES.len;
pub const MAX_NTT_LOG2: usize = 23;

// Precomputed cumulative modulus products M[k] = prod_{i=0..k} P_i
pub const CUM_MOD: [NUM_PRIMES]u256 = blk: {
    var m: [NUM_PRIMES]u256 = undefined;
    var prod: u256 = 1;
    for (0..NUM_PRIMES) |i| {
        prod *= PRIMES[i].p;
        m[i] = prod;
    }
    break :blk m;
};

// Precomputed Garner inverses: GARNER_INV[k] = (prod_{j<k} P_j)^-1 mod P_k
const GARNER_INV: [NUM_PRIMES]u32 = blk: {
    @setEvalBranchQuota(10000);
    var inv: [NUM_PRIMES]u32 = undefined;
    inv[0] = 1;
    for (1..NUM_PRIMES) |k| {
        var prod_mod: u64 = 1;
        const pk: u64 = PRIMES[k].p;
        for (0..k) |j| {
            prod_mod = (prod_mod * (PRIMES[j].p % pk)) % pk;
        }
        inv[k] = modPowConst(prod_mod, pk - 2, pk);
    }
    break :blk inv;
};

// Precomputed P_j mod P_k for fast Garner evaluation
const PAIR_INV: [NUM_PRIMES][NUM_PRIMES]u32 = blk: {
    @setEvalBranchQuota(20000);
    var tbl: [NUM_PRIMES][NUM_PRIMES]u32 = undefined;
    for (0..NUM_PRIMES) |i| {
        for (0..NUM_PRIMES) |j| {
            tbl[i][j] = if (i < j) modPowConst(PRIMES[i].p, PRIMES[j].p - 2, PRIMES[j].p) else 0;
        }
    }
    break :blk tbl;
};

// =========================================================================
// Modular arithmetic primitives
// =========================================================================

inline fn modPow(base_in: u64, exp_in: u64, mod: u64) u32 {
    var result: u64 = 1;
    var base: u64 = base_in % mod;
    var exp: u64 = exp_in;
    while (exp > 0) : (exp >>= 1) {
        if ((exp & 1) != 0) result = (result * base) % mod;
        base = (base * base) % mod;
    }
    return @intCast(result);
}

inline fn barrettReduce(comptime spec: PrimeSpec, x: u64) u32 {
    const q: u64 = @intCast((@as(u128, x) * spec.barrett_mu) >> 64);
    var r: u64 = x -% q *% spec.p;
    if (r >= spec.p) r -= spec.p;
    return @intCast(r);
}

inline fn barrettMul(comptime spec: PrimeSpec, a: u32, b: u32) u32 {
    return barrettReduce(spec, @as(u64, a) * @as(u64, b));
}

inline fn montReduce(comptime spec: PrimeSpec, t: u64) u32 {
    const m: u32 = @as(u32, @truncate(t)) *% spec.mont_inv;
    const u: u32 = @intCast((t + @as(u64, m) * @as(u64, spec.p)) >> 32);
    return u; // in [0, 2P) when t < 2P * 2^32 (or [0, 2P) for lazy inputs)
}

inline fn montMulLazy(comptime spec: PrimeSpec, a: u32, b: u32) u32 {
    return montReduce(spec, @as(u64, a) * @as(u64, b));
}

inline fn montToStrict(comptime spec: PrimeSpec, a: u32) u32 {
    var r = montReduce(spec, @as(u64, a));
    if (r >= spec.p) r -= spec.p;
    return r;
}

inline fn toMont(comptime spec: PrimeSpec, a: u32) u32 {
    var r = montReduce(spec, @as(u64, a) * @as(u64, spec.mont_r2));
    if (r >= spec.p) r -= spec.p;
    return r;
}

// Shoup modular multiply: for ANY x in [0, 4P) and w in [0, P) with 4P < 2^32,
// returns r == x * w (mod P) with r strictly in [0, 2P), ZERO branches!
inline fn shoupMul(comptime spec: PrimeSpec, x: u32, w: u32, w_shoup: u32) u32 {
    const q: u32 = @intCast((@as(u64, x) * @as(u64, w_shoup)) >> 32);
    return x *% w -% q *% spec.p;
}

inline fn add2P(comptime spec: PrimeSpec, a: u32, b: u32) u32 {
    const s = a + b;
    return if (s >= spec.p2) s - spec.p2 else s;
}

inline fn sub2P(comptime spec: PrimeSpec, a: u32, b: u32) u32 {
    return if (a >= b) a - b else a + spec.p2 - b;
}

inline fn shrinkP(comptime spec: PrimeSpec, a: u32) u32 {
    var r = a;
    if (r >= spec.p2) r -= spec.p2;
    if (r >= spec.p) r -= spec.p;
    return r;
}

// SIMD Shoup modular multiply for 4 lanes (portable SSE2/NEON/AVX2)
const Vec4u32 = @Vector(4, u32);
const Vec4u64 = @Vector(4, u64);

inline fn shoupMulVec4(comptime spec: PrimeSpec, x: Vec4u32, w: Vec4u32, ws: Vec4u32) Vec4u32 {
    const x64: Vec4u64 = x;
    const ws64: Vec4u64 = ws;
    const q: Vec4u32 = @truncate((x64 * ws64) >> @splat(32));
    const p_vec: Vec4u32 = @splat(spec.p);
    return x *% w -% q *% p_vec;
}

inline fn add2PVec4(comptime spec: PrimeSpec, a: Vec4u32, b: Vec4u32) Vec4u32 {
    const s = a + b;
    const p2_vec: Vec4u32 = @splat(spec.p2);
    return @select(u32, s >= p2_vec, s -% p2_vec, s);
}

inline fn sub2PVec4(comptime spec: PrimeSpec, a: Vec4u32, b: Vec4u32) Vec4u32 {
    const p2_vec: Vec4u32 = @splat(spec.p2);
    const d = a + p2_vec - b;
    return @select(u32, d >= p2_vec, d -% p2_vec, d);
}

// =========================================================================
// Cached Twiddle Tables (per-prime, lazily grown, thread-safe)
// =========================================================================

// Flat stage-indexed twiddle layout:
// For stage half-size h = 1, 2, 4, ..., N/2:
//   fwd_w[h + j]  = w_{2h}^j      for j in 0..h
//   fwd_ws[h + j] = shoup(w_{2h}^j)
//   inv_w[h + j]  = w_{2h}^{-j}
//   inv_ws[h + j] = shoup(w_{2h}^{-j})
// For radix-4 at quarter-size q (block m = 4q), we need w_{4q}^j, w_{4q}^{2j}, w_{4q}^{3j}:
//   w_{4q}^j   is at offset 2q + j  (the first half of stage h = 2q!)
//   w_{4q}^{2j} is at offset q + j  (the full stage h = q!)
//   w_{4q}^{3j} is stored in a dedicated r4_w3 table at offset q + j!
// Notice all three are CONTIGUOUS arrays of length q -> direct SIMD vector loads!
pub const MAX_CONV_LEN: usize = 1 << 22;

const TwiddleTable = struct {
    refcount: std.atomic.Value(usize),
    max_n: usize,
    fwd_w: []u32,
    fwd_ws: []u32,
    inv_w: []u32,
    inv_ws: []u32,
    fwd_w3: []u32,
    fwd_w3s: []u32,
    inv_w3: []u32,
    inv_w3s: []u32,
    fwd_mont: []u32,
    inv_mont: []u32,

    fn destroy(self: *TwiddleTable) void {
        alloc.free(self.fwd_w);
        alloc.free(self.fwd_ws);
        alloc.free(self.inv_w);
        alloc.free(self.inv_ws);
        alloc.free(self.fwd_w3);
        alloc.free(self.fwd_w3s);
        alloc.free(self.inv_w3);
        alloc.free(self.inv_w3s);
        alloc.free(self.fwd_mont);
        alloc.free(self.inv_mont);
        alloc.destroy(self);
    }

    fn release(self: *const TwiddleTable) void {
        const mut: *TwiddleTable = @constCast(self);
        if (mut.refcount.fetchSub(1, .acq_rel) == 1) {
            mut.destroy();
        }
    }
};

// Six full and four half-size u32 arrays per table. Across all six
// primes retain at most 48 MiB of data plus six table headers. Larger
// transforms still work, but release their scratch tables with the caller.
const MAX_CACHED_N: usize = 1 << 18;

const TwiddleCache = struct {
    mutex: std.Thread.Mutex = .{},
    current: ?*TwiddleTable = null,

    fn acquire(self: *TwiddleCache, comptime spec: PrimeSpec, n: usize) !*const TwiddleTable {
        if (n > (@as(usize, 1) << MAX_NTT_LOG2)) return error.TransformTooLarge;
        self.mutex.lock();
        if (self.current) |cur| {
            if (n <= cur.max_n) {
                _ = cur.refcount.fetchAdd(1, .monotonic);
                self.mutex.unlock();
                return cur;
            }
        }
        const prev_max: usize = if (self.current) |cur| cur.max_n else 0;
        var cap: usize = if (prev_max == 0) 4096 else prev_max;
        while (cap < n) cap <<= 1;
        if (cap > (@as(usize, 1) << MAX_NTT_LOG2)) {
            self.mutex.unlock();
            return error.TransformTooLarge;
        }
        self.mutex.unlock();

        // Build new immutable table outside the lock to minimize contention
        const tbl = try alloc.create(TwiddleTable);
        errdefer alloc.destroy(tbl);
        const new_fwd_w = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_fwd_w);
        const new_fwd_ws = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_fwd_ws);
        const new_inv_w = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_inv_w);
        const new_inv_ws = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_inv_ws);
        const new_fwd_w3 = try alloc.alloc(u32, cap / 2);
        errdefer alloc.free(new_fwd_w3);
        const new_fwd_w3s = try alloc.alloc(u32, cap / 2);
        errdefer alloc.free(new_fwd_w3s);
        const new_inv_w3 = try alloc.alloc(u32, cap / 2);
        errdefer alloc.free(new_inv_w3);
        const new_inv_w3s = try alloc.alloc(u32, cap / 2);
        errdefer alloc.free(new_inv_w3s);
        const new_fwd_mont = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_fwd_mont);
        const new_inv_mont = try alloc.alloc(u32, cap);
        errdefer alloc.free(new_inv_mont);

        new_fwd_w[0] = 1;
        new_fwd_ws[0] = shoupPrecomp(1, spec.p);
        new_inv_w[0] = 1;
        new_inv_ws[0] = shoupPrecomp(1, spec.p);
        new_fwd_mont[0] = toMont(spec, 1);
        new_inv_mont[0] = toMont(spec, 1);

        var h: usize = 1;
        while (h < cap) : (h <<= 1) {
            const m = h << 1;
            const root = modPow(spec.g, (spec.p - 1) / m, spec.p);
            const iroot = modPow(root, spec.p - 2, spec.p);
            var wf: u64 = 1;
            var wi: u64 = 1;
            for (0..h) |j| {
                const wf32: u32 = @intCast(wf);
                const wi32: u32 = @intCast(wi);
                new_fwd_w[h + j] = wf32;
                new_fwd_ws[h + j] = shoupPrecomp(wf32, spec.p);
                new_inv_w[h + j] = wi32;
                new_inv_ws[h + j] = shoupPrecomp(wi32, spec.p);
                new_fwd_mont[h + j] = toMont(spec, wf32);
                new_inv_mont[h + j] = toMont(spec, wi32);
                wf = (wf * root) % spec.p;
                wi = (wi * iroot) % spec.p;
            }
            if (h >= 2) {
                const q = h >> 1;
                const root3 = modPow(root, 3, spec.p);
                const iroot3 = modPow(iroot, 3, spec.p);
                var wf3: u64 = 1;
                var wi3: u64 = 1;
                for (0..q) |j| {
                    const wf3_32: u32 = @intCast(wf3);
                    const wi3_32: u32 = @intCast(wi3);
                    new_fwd_w3[q + j] = wf3_32;
                    new_fwd_w3s[q + j] = shoupPrecomp(wf3_32, spec.p);
                    new_inv_w3[q + j] = wi3_32;
                    new_inv_w3s[q + j] = shoupPrecomp(wi3_32, spec.p);
                    wf3 = (wf3 * root3) % spec.p;
                    wi3 = (wi3 * iroot3) % spec.p;
                }
            }
        }

        tbl.* = .{
            .refcount = std.atomic.Value(usize).init(2), // 1 for cache + 1 for caller
            .max_n = cap,
            .fwd_w = new_fwd_w,
            .fwd_ws = new_fwd_ws,
            .inv_w = new_inv_w,
            .inv_ws = new_inv_ws,
            .fwd_w3 = new_fwd_w3,
            .fwd_w3s = new_fwd_w3s,
            .inv_w3 = new_inv_w3,
            .inv_w3s = new_inv_w3s,
            .fwd_mont = new_fwd_mont,
            .inv_mont = new_inv_mont,
        };

        if (cap > MAX_CACHED_N) {
            tbl.release(); // drop the unpublished cache reference
            return tbl;
        }
        self.mutex.lock();
        if (self.current) |cur| {
            if (cur.max_n >= cap) {
                // Another thread already installed an equal-or-larger table
                _ = cur.refcount.fetchAdd(1, .monotonic);
                self.mutex.unlock();
                tbl.destroy();
                return cur;
            }
            self.current = tbl;
            self.mutex.unlock();
            cur.release(); // Safely deferred until any active readers finish!
            return tbl;
        }
        self.current = tbl;
        self.mutex.unlock();
        return tbl;
    }
};

var g_twiddles: [NUM_PRIMES]TwiddleCache = [_]TwiddleCache{.{}} ** NUM_PRIMES;

// =========================================================================
// NTT Implementations (all 6 variants for clean ablation)
// =========================================================================

// Variant 0: Direct Zig port of benchmarks/competitive/frontier/ntt_control.c
fn nttScalarMod(comptime spec: PrimeSpec, a: []u32, inverse: bool) void {
    const n = a.len;
    var j: usize = 0;
    for (1..n) |i| {
        var bit = n >> 1;
        while ((j & bit) != 0) : (bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) std.mem.swap(u32, &a[i], &a[j]);
    }
    var len: usize = 2;
    while (len <= n) : (len <<= 1) {
        var root = modPow(spec.g, (spec.p - 1) / len, spec.p);
        if (inverse) root = modPow(root, spec.p - 2, spec.p);
        const half = len >> 1;
        var i: usize = 0;
        while (i < n) : (i += len) {
            var w: u64 = 1;
            for (i..i + half) |k| {
                const x = a[k];
                const y: u32 = @intCast((@as(u64, a[k + half]) * w) % spec.p);
                a[k] = if (x + y >= spec.p) x + y - spec.p else x + y;
                a[k + half] = if (x >= y) x - y else x + spec.p - y;
                w = (w * root) % spec.p;
            }
        }
    }
    if (inverse) {
        const scale: u64 = modPow(n, spec.p - 2, spec.p);
        for (a) |*v| v.* = @intCast((@as(u64, v.*) * scale) % spec.p);
    }
}

// Variant 1: DIF/DIT Radix-2 + Precomputed Twiddles + Barrett Reduction
fn nttBarrettR2Fwd(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m = n;
    while (m >= 2) : (m >>= 1) {
        const half = m >> 1;
        const ws = tw.fwd_w[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = a[i + j + half];
                a[i + j] = if (u + v >= spec.p) u + v - spec.p else u + v;
                const diff = if (u >= v) u - v else u + spec.p - v;
                a[i + j + half] = barrettMul(spec, diff, ws[j]);
            }
        }
    }
}

fn nttBarrettR2Inv(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m: usize = 2;
    while (m <= n) : (m <<= 1) {
        const half = m >> 1;
        const ws = tw.inv_w[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = barrettMul(spec, a[i + j + half], ws[j]);
                a[i + j] = if (u + v >= spec.p) u + v - spec.p else u + v;
                a[i + j + half] = if (u >= v) u - v else u + spec.p - v;
            }
        }
    }
    const scale = modPow(n, spec.p - 2, spec.p);
    for (a) |*v| v.* = barrettMul(spec, v.*, scale);
}

// Variant 2: DIF/DIT Radix-2 + Montgomery REDC (lazy [0, 2P))
fn nttMontR2Fwd(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    for (a) |*v| v.* = toMont(spec, v.*);
    var m = n;
    while (m >= 2) : (m >>= 1) {
        const half = m >> 1;
        const ws = tw.fwd_mont[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = a[i + j + half];
                a[i + j] = add2P(spec, u, v);
                const diff = u + spec.p2 - v; // in (0, 4P)
                a[i + j + half] = montMulLazy(spec, diff, ws[j]);
            }
        }
    }
}

fn nttMontR2Inv(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m: usize = 2;
    while (m <= n) : (m <<= 1) {
        const half = m >> 1;
        const ws = tw.inv_mont[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = montMulLazy(spec, a[i + j + half], ws[j]);
                a[i + j] = add2P(spec, u, v);
                a[i + j + half] = sub2P(spec, u, v);
            }
        }
    }
    // Convert out of Montgomery domain and divide by n in one Montgomery mul!
    const inv_n = modPow(n, spec.p - 2, spec.p);
    for (a) |*v| {
        const r = montReduce(spec, @as(u64, v.*) * @as(u64, inv_n));
        v.* = shrinkP(spec, r);
    }
}

// Variant 3: DIF/DIT Radix-2 + Shoup lazy [0, 2P)
fn nttShoupR2Fwd(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m = n;
    while (m >= 2) : (m >>= 1) {
        const half = m >> 1;
        const ws = tw.fwd_w[half..m];
        const wss = tw.fwd_ws[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = a[i + j + half];
                a[i + j] = add2P(spec, u, v);
                a[i + j + half] = shoupMul(spec, u + spec.p2 - v, ws[j], wss[j]);
            }
        }
    }
}

fn nttShoupR2Inv(comptime spec: PrimeSpec, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m: usize = 2;
    while (m <= n) : (m <<= 1) {
        const half = m >> 1;
        const ws = tw.inv_w[half..m];
        const wss = tw.inv_ws[half..m];
        var i: usize = 0;
        while (i < n) : (i += m) {
            for (0..half) |j| {
                const u = a[i + j];
                const v = shoupMul(spec, a[i + j + half], ws[j], wss[j]);
                a[i + j] = add2P(spec, u, v);
                a[i + j + half] = sub2P(spec, u, v);
            }
        }
    }
    const inv_n = modPow(n, spec.p - 2, spec.p);
    const inv_ns = shoupPrecomp(inv_n, spec.p);
    for (a) |*v| v.* = shrinkP(spec, shoupMul(spec, v.*, inv_n, inv_ns));
}

// Variant 4 & 5: DIF/DIT Radix-4 + Shoup lazy [0, 2P) (scalar and SIMD)
fn nttShoupR4Fwd(comptime spec: PrimeSpec, comptime use_simd: bool, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    var m = n;
    const img_v: Vec4u32 = @splat(spec.img);
    const imgs_v: Vec4u32 = @splat(spec.img_shoup);
    const p2_v: Vec4u32 = @splat(spec.p2);

    while (m >= 4) : (m >>= 2) {
        const q = m >> 2;
        const h = m >> 1;
        const w1 = tw.fwd_w[h .. h + q];
        const w1s = tw.fwd_ws[h .. h + q];
        const w2 = tw.fwd_w[q .. q + q];
        const w2s = tw.fwd_ws[q .. q + q];
        const w3 = tw.fwd_w3[q .. q + q];
        const w3s = tw.fwd_w3s[q .. q + q];

        var i: usize = 0;
        while (i < n) : (i += m) {
            const p0 = a[i .. i + q];
            const p1 = a[i + q .. i + h];
            const p2 = a[i + h .. i + h + q];
            const p3 = a[i + h + q .. i + m];

            var j: usize = 0;
            if (use_simd and q >= 4) {
                while (j + 4 <= q) : (j += 4) {
                    const a0: Vec4u32 = p0[j..][0..4].*;
                    const a1: Vec4u32 = p1[j..][0..4].*;
                    const a2: Vec4u32 = p2[j..][0..4].*;
                    const a3: Vec4u32 = p3[j..][0..4].*;

                    const t0 = add2PVec4(spec, a0, a2);
                    const t1 = sub2PVec4(spec, a0, a2);
                    const t2 = add2PVec4(spec, a1, a3);
                    const t3 = shoupMulVec4(spec, a1 + p2_v - a3, img_v, imgs_v);

                    p0[j..][0..4].* = add2PVec4(spec, t0, t2);
                    p1[j..][0..4].* = shoupMulVec4(spec, t0 + p2_v - t2, w2[j..][0..4].*, w2s[j..][0..4].*);
                    p2[j..][0..4].* = shoupMulVec4(spec, t1 + t3, w1[j..][0..4].*, w1s[j..][0..4].*);
                    p3[j..][0..4].* = shoupMulVec4(spec, t1 + p2_v - t3, w3[j..][0..4].*, w3s[j..][0..4].*);
                }
            }
            while (j < q) : (j += 1) {
                const a0 = p0[j];
                const a1 = p1[j];
                const a2 = p2[j];
                const a3 = p3[j];

                const t0 = add2P(spec, a0, a2);
                const t1 = sub2P(spec, a0, a2);
                const t2 = add2P(spec, a1, a3);
                const t3 = shoupMul(spec, a1 + spec.p2 - a3, spec.img, spec.img_shoup);

                p0[j] = add2P(spec, t0, t2);
                p1[j] = shoupMul(spec, t0 + spec.p2 - t2, w2[j], w2s[j]);
                p2[j] = shoupMul(spec, t1 + t3, w1[j], w1s[j]);
                p3[j] = shoupMul(spec, t1 + spec.p2 - t3, w3[j], w3s[j]);
            }
        }
    }
    // If log2(n) is odd, finish with a single radix-2 stage (m == 2, w = 1)
    if (m == 2) {
        var i: usize = 0;
        while (i < n) : (i += 2) {
            const u = a[i];
            const v = a[i + 1];
            a[i] = add2P(spec, u, v);
            a[i + 1] = sub2P(spec, u, v);
        }
    }
}

fn nttShoupR4Inv(comptime spec: PrimeSpec, comptime use_simd: bool, a: []u32, tw: *const TwiddleTable) void {
    const n = a.len;
    const iimg_v: Vec4u32 = @splat(spec.iimg);
    const iimgs_v: Vec4u32 = @splat(spec.iimg_shoup);
    const p2_v: Vec4u32 = @splat(spec.p2);

    // Exact reverse of nttShoupR4Fwd: if log2(n) is odd, start with m = 2 radix-2 stage
    var m: usize = 4;
    if ((@ctz(n) & 1) != 0) {
        var i: usize = 0;
        while (i < n) : (i += 2) {
            const u = a[i];
            const v = a[i + 1];
            a[i] = add2P(spec, u, v);
            a[i + 1] = sub2P(spec, u, v);
        }
        m = 8;
    }

    while (m <= n) : (m <<= 2) {
        const q = m >> 2;
        const h = m >> 1;
        const iw1 = tw.inv_w[h .. h + q];
        const iw1s = tw.inv_ws[h .. h + q];
        const iw2 = tw.inv_w[q .. q + q];
        const iw2s = tw.inv_ws[q .. q + q];
        const iw3 = tw.inv_w3[q .. q + q];
        const iw3s = tw.inv_w3s[q .. q + q];

        var i: usize = 0;
        while (i < n) : (i += m) {
            const p0 = a[i .. i + q];
            const p1 = a[i + q .. i + h];
            const p2 = a[i + h .. i + h + q];
            const p3 = a[i + h + q .. i + m];

            var j: usize = 0;
            if (use_simd and q >= 4) {
                while (j + 4 <= q) : (j += 4) {
                    const b0: Vec4u32 = p0[j..][0..4].*;
                    const b1 = shoupMulVec4(spec, p1[j..][0..4].*, iw2[j..][0..4].*, iw2s[j..][0..4].*);
                    const b2 = shoupMulVec4(spec, p2[j..][0..4].*, iw1[j..][0..4].*, iw1s[j..][0..4].*);
                    const b3 = shoupMulVec4(spec, p3[j..][0..4].*, iw3[j..][0..4].*, iw3s[j..][0..4].*);

                    const v0 = add2PVec4(spec, b0, b1);
                    const v1 = sub2PVec4(spec, b0, b1);
                    const v2 = add2PVec4(spec, b2, b3);
                    const v3 = shoupMulVec4(spec, b2 + p2_v - b3, iimg_v, iimgs_v);

                    p0[j..][0..4].* = add2PVec4(spec, v0, v2);
                    p1[j..][0..4].* = add2PVec4(spec, v1, v3);
                    p2[j..][0..4].* = sub2PVec4(spec, v0, v2);
                    p3[j..][0..4].* = sub2PVec4(spec, v1, v3);
                }
            }
            while (j < q) : (j += 1) {
                const b0 = p0[j];
                const b1 = shoupMul(spec, p1[j], iw2[j], iw2s[j]);
                const b2 = shoupMul(spec, p2[j], iw1[j], iw1s[j]);
                const b3 = shoupMul(spec, p3[j], iw3[j], iw3s[j]);

                const v0 = add2P(spec, b0, b1);
                const v1 = sub2P(spec, b0, b1);
                const v2 = add2P(spec, b2, b3);
                const v3 = shoupMul(spec, b2 + spec.p2 - b3, spec.iimg, spec.iimg_shoup);

                p0[j] = add2P(spec, v0, v2);
                p1[j] = add2P(spec, v1, v3);
                p2[j] = sub2P(spec, v0, v2);
                p3[j] = sub2P(spec, v1, v3);
            }
        }
    }

    const inv_n = modPow(n, spec.p - 2, spec.p);
    const inv_ns = shoupPrecomp(inv_n, spec.p);
    const inv_nv: Vec4u32 = @splat(inv_n);
    const inv_nsv: Vec4u32 = @splat(inv_ns);
    const p_v: Vec4u32 = @splat(spec.p);

    var idx: usize = 0;
    if (use_simd and n >= 4) {
        while (idx + 4 <= n) : (idx += 4) {
            const v: Vec4u32 = a[idx..][0..4].*;
            var r = shoupMulVec4(spec, v, inv_nv, inv_nsv);
            r = @select(u32, r >= p_v, r -% p_v, r);
            a[idx..][0..4].* = r;
        }
    }
    while (idx < n) : (idx += 1) {
        a[idx] = shrinkP(spec, shoupMul(spec, a[idx], inv_n, inv_ns));
    }
}

// Pointwise multiply two transformed arrays in [0, 2P) -> [0, P)
fn pointwiseMul(comptime spec: PrimeSpec, variant: NttVariant, a: []u32, b: []const u32) void {
    switch (variant) {
        .scalar_mod => {
            for (a, b) |*x, y| x.* = @intCast((@as(u64, x.*) * @as(u64, y)) % spec.p);
        },
        .montgomery_r2 => {
            for (a, b) |*x, y| x.* = montMulLazy(spec, x.*, y);
        },
        else => {
            // Inputs in [0, 2P): shrink to [0, P) then Barrett multiply (zero division!)
            for (a, b) |*x, y| {
                const xv = if (x.* >= spec.p) x.* - spec.p else x.*;
                const yv = if (y >= spec.p) y - spec.p else y;
                x.* = barrettMul(spec, xv, yv);
            }
        },
    }
}

fn convolvePrime(
    comptime prime_idx: usize,
    variant: NttVariant,
    a_in: []const i64,
    b_in: []const i64,
    n_fft: usize,
    correlate: bool,
    out_buf: []u32,
    tmp_buf: []u32,
) !void {
    const spec = PRIMES[prime_idx];
    const tw_opt: ?*const TwiddleTable = if (variant != .scalar_mod) try g_twiddles[prime_idx].acquire(spec, n_fft) else null;
    defer if (tw_opt) |t| t.release();

    const p_i64: i64 = @intCast(spec.p);
    // Load a_in mod P
    for (a_in, 0..) |v, i| {
        const rem = @rem(v, p_i64);
        out_buf[i] = @intCast(if (rem < 0) rem + p_i64 else rem);
    }
    @memset(out_buf[a_in.len..n_fft], 0);

    // Load b_in (or reversed b_in for cross-correlation) mod P
    if (correlate) {
        const nb = b_in.len;
        for (0..nb) |i| {
            const v = b_in[nb - 1 - i];
            const rem = @rem(v, p_i64);
            tmp_buf[i] = @intCast(if (rem < 0) rem + p_i64 else rem);
        }
    } else {
        for (b_in, 0..) |v, i| {
            const rem = @rem(v, p_i64);
            tmp_buf[i] = @intCast(if (rem < 0) rem + p_i64 else rem);
        }
    }
    @memset(tmp_buf[b_in.len..n_fft], 0);

    if (n_fft == 1) {
        out_buf[0] = barrettMul(spec, out_buf[0], tmp_buf[0]);
        return;
    }

    switch (variant) {
        .scalar_mod => {
            nttScalarMod(spec, out_buf[0..n_fft], false);
            nttScalarMod(spec, tmp_buf[0..n_fft], false);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttScalarMod(spec, out_buf[0..n_fft], true);
        },
        .barrett_r2 => {
            const tw = tw_opt.?;
            nttBarrettR2Fwd(spec, out_buf[0..n_fft], tw);
            nttBarrettR2Fwd(spec, tmp_buf[0..n_fft], tw);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttBarrettR2Inv(spec, out_buf[0..n_fft], tw);
        },
        .montgomery_r2 => {
            const tw = tw_opt.?;
            nttMontR2Fwd(spec, out_buf[0..n_fft], tw);
            nttMontR2Fwd(spec, tmp_buf[0..n_fft], tw);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttMontR2Inv(spec, out_buf[0..n_fft], tw);
        },
        .shoup_r2 => {
            const tw = tw_opt.?;
            nttShoupR2Fwd(spec, out_buf[0..n_fft], tw);
            nttShoupR2Fwd(spec, tmp_buf[0..n_fft], tw);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttShoupR2Inv(spec, out_buf[0..n_fft], tw);
        },
        .shoup_r4 => {
            const tw = tw_opt.?;
            nttShoupR4Fwd(spec, false, out_buf[0..n_fft], tw);
            nttShoupR4Fwd(spec, false, tmp_buf[0..n_fft], tw);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttShoupR4Inv(spec, false, out_buf[0..n_fft], tw);
        },
        .shoup_r4_simd => {
            const tw = tw_opt.?;
            nttShoupR4Fwd(spec, true, out_buf[0..n_fft], tw);
            nttShoupR4Fwd(spec, true, tmp_buf[0..n_fft], tw);
            pointwiseMul(spec, variant, out_buf[0..n_fft], tmp_buf[0..n_fft]);
            nttShoupR4Inv(spec, true, out_buf[0..n_fft], tw);
        },
    }
}

// Overlap-add NTT for skewed unequal lengths (e.g., na << nb):
// Transforms shorter sequence ONCE and processes longer sequence in blocks of size B.
fn convolvePrimeOverlapAdd(
    comptime prime_idx: usize,
    variant: NttVariant,
    short: []const i64,
    long: []const i64,
    rev_short: bool,
    rev_long: bool,
    out_len: usize,
    out_buf: []u32,
) !void {
    _ = variant;
    const spec = PRIMES[prime_idx];
    const ns = short.len;
    const nl = long.len;
    // Choose block size B ~ next_pow2(ns) (min 64), FFT size = 2 * B (fits B + ns - 1)
    var block_sz: usize = 64;
    while (block_sz < ns) block_sz <<= 1;
    const n_fft = block_sz << 1;
    const tw = try g_twiddles[prime_idx].acquire(spec, n_fft);
    defer tw.release();

    const short_fft = try alloc.alloc(u32, n_fft);
    defer alloc.free(short_fft);
    const blk_fft = try alloc.alloc(u32, n_fft);
    defer alloc.free(blk_fft);

    const p_i64: i64 = @intCast(spec.p);
    for (0..ns) |i| {
        const v = if (rev_short) short[ns - 1 - i] else short[i];
        const rem = @rem(v, p_i64);
        short_fft[i] = @intCast(if (rem < 0) rem + p_i64 else rem);
    }
    @memset(short_fft[ns..n_fft], 0);
    nttShoupR4Fwd(spec, true, short_fft, tw);

    @memset(out_buf[0..out_len], 0);
    var offset: usize = 0;
    while (offset < nl) : (offset += block_sz) {
        const chunk = @min(block_sz, nl - offset);
        for (0..chunk) |j| {
            const v = if (rev_long) long[nl - 1 - (offset + j)] else long[offset + j];
            const rem = @rem(v, p_i64);
            blk_fft[j] = @intCast(if (rem < 0) rem + p_i64 else rem);
        }
        @memset(blk_fft[chunk..n_fft], 0);
        nttShoupR4Fwd(spec, true, blk_fft, tw);
        pointwiseMul(spec, .shoup_r4_simd, blk_fft, short_fft);
        nttShoupR4Inv(spec, true, blk_fft, tw);

        const valid = @min(chunk + ns - 1, out_len -| offset);
        for (0..valid) |j| {
            const s = out_buf[offset + j] + blk_fft[j];
            out_buf[offset + j] = if (s >= spec.p) s - spec.p else s;
        }
    }
}

// =========================================================================
// Proven Bounds & Exact Multi-Prime Garner CRT Reconstruction
// =========================================================================

pub const InputStats = struct {
    na: usize,
    nb: usize,
    nnz_a: usize,
    nnz_b: usize,
    max_a: u64,
    max_b: u64,
    has_neg: bool,
    bound: u256, // proven exact max |c[k]|
    num_primes: u8, // minimum primes in 1..6 guaranteeing unique reconstruction
    bound_exceeds_crt: bool, // true if even 6 primes cannot uniquely reconstruct
};

pub fn analyzeInputs(a: []const i64, b: []const i64, mode: ConvMode, out_len: usize) InputStats {
    var max_a: u64 = 0;
    var nnz_a: usize = 0;
    var has_neg = false;
    for (a) |v| {
        if (v != 0) {
            nnz_a += 1;
            if (v < 0) has_neg = true;
            const mag: u64 = @abs(v);
            if (mag > max_a) max_a = mag;
        }
    }
    var max_b: u64 = 0;
    var nnz_b: usize = 0;
    for (b) |v| {
        if (v != 0) {
            nnz_b += 1;
            if (v < 0) has_neg = true;
            const mag: u64 = @abs(v);
            if (mag > max_b) max_b = mag;
        }
    }
    const k_lin: u256 = @min(nnz_a, nnz_b);
    const max_terms: u256 = if (mode == .cyclic and out_len > 0) blk: {
        const full = a.len + b.len -| 1;
        const wraps: u256 = (full + out_len - 1) / out_len;
        break :blk @min(k_lin * wraps, @as(u256, nnz_a) * @as(u256, nnz_b));
    } else k_lin;

    const bound: u256 = max_terms * @as(u256, max_a) * @as(u256, max_b);
    const needed: u256 = if (has_neg) bound * 2 + 1 else bound + 1;
    const bound_exceeds_crt = needed > CUM_MOD[NUM_PRIMES - 1];
    var num_primes: u8 = 1;
    while (num_primes < NUM_PRIMES and CUM_MOD[num_primes - 1] < needed) : (num_primes += 1) {}
    return .{
        .na = a.len,
        .nb = b.len,
        .nnz_a = nnz_a,
        .nnz_b = nnz_b,
        .max_a = max_a,
        .max_b = max_b,
        .has_neg = has_neg,
        .bound = bound,
        .num_primes = num_primes,
        .bound_exceeds_crt = bound_exceeds_crt,
    };
}

// Reconstruct exact signed i256 from k residues r[0..k) using Garner's algorithm.
pub fn crtReconstruct(comptime k: usize, r: [k]u32, signed: bool) i256 {
    if (k == 1) {
        const p0: u32 = PRIMES[0].p;
        if (signed and r[0] > p0 / 2) return @as(i256, r[0]) - @as(i256, p0);
        return @as(i256, r[0]);
    }
    if (k == 2) {
        const p0: u64 = PRIMES[0].p;
        const p1: u64 = PRIMES[1].p;
        const r0: u64 = r[0];
        const r1: u64 = r[1];
        const diff = (r1 + p1 - (r0 % p1)) % p1;
        const t1 = (diff * PAIR_INV[0][1]) % p1;
        const x: u64 = r0 + t1 * p0;
        const m2: u64 = @intCast(CUM_MOD[1]);
        if (signed and x > m2 / 2) return @as(i256, x) - @as(i256, m2);
        return @as(i256, x);
    }
    // General Garner's algorithm for k = 3..6:
    // Compute mixed-radix digits c[0..k) where x = sum_{j=0..k-1} c[j] * prod_{i<j} P_i.
    var c: [k]u32 = undefined;
    c[0] = r[0];
    inline for (1..k) |j| {
        const pj: u64 = PRIMES[j].p;
        // Evaluate x_{j-1} mod P_j via Horner's rule over mixed-radix digits
        var val: u64 = c[j - 1] % pj;
        var idx: usize = j - 1;
        while (idx > 0) {
            idx -= 1;
            val = (val * (PRIMES[idx].p % pj) + c[idx]) % pj;
        }
        const diff = (r[j] + pj - val) % pj;
        c[j] = @intCast((diff * GARNER_INV[j]) % pj);
    }
    // Assemble x in u256
    var x: u256 = c[k - 1];
    var idx: usize = k - 1;
    while (idx > 0) {
        idx -= 1;
        x = x * PRIMES[idx].p + c[idx];
    }
    const mod_k = CUM_MOD[k - 1];
    if (signed and x > mod_k / 2) {
        return -@as(i256, @intCast(mod_k - x));
    }
    return @as(i256, @intCast(x));
}

// =========================================================================
// Direct Convolution (dense & sparse-aware, exact i64/i128/i256)
// =========================================================================

const SparseTerm = struct {
    idx: u32,
    val: i64,
};

fn convolveDirectI64Buf(a: []const i64, b: []const i64, acc: []i64, stats: InputStats) void {
    const out_len = acc.len;
    @memset(acc, 0);
    if (out_len == 0 or stats.nnz_a == 0 or stats.nnz_b == 0) return;

    // If both operands are sparse (< 15% non-zero), compact into (idx, val) pairs
    // so inner loop runs in true O(nnz_a * nnz_b) instead of O(nnz_a * nb)!
    const both_sparse = (stats.nnz_a * 7 < a.len) and (stats.nnz_b * 7 < b.len) and
        (a.len <= std.math.maxInt(u32)) and (b.len <= std.math.maxInt(u32));
    if (both_sparse) {
        const sa = alloc.alloc(SparseTerm, stats.nnz_a) catch null;
        const sb = alloc.alloc(SparseTerm, stats.nnz_b) catch null;
        if (sa != null and sb != null) {
            defer alloc.free(sa.?);
            defer alloc.free(sb.?);
            var ka: usize = 0;
            for (a, 0..) |av, i| {
                if (av != 0 and i < out_len) {
                    sa.?[ka] = .{ .idx = @intCast(i), .val = av };
                    ka += 1;
                }
            }
            var kb: usize = 0;
            for (b, 0..) |bv, j| {
                if (bv != 0 and j < out_len) {
                    sb.?[kb] = .{ .idx = @intCast(j), .val = bv };
                    kb += 1;
                }
            }
            for (sa.?[0..ka]) |ta| {
                const base: usize = ta.idx;
                const av = ta.val;
                for (sb.?[0..kb]) |tb| {
                    const pos = base + tb.idx;
                    if (pos >= out_len) break;
                    acc[pos] +%= av *% tb.val;
                }
            }
            return;
        }
        if (sa) |p| alloc.free(p);
        if (sb) |p| alloc.free(p);
    }

    const nb = b.len;
    const a_sparser = stats.nnz_a * nb <= stats.nnz_b * a.len;
    if (a_sparser) {
        for (a, 0..) |av, i| {
            if (av == 0 or i >= out_len) continue;
            const max_j = @min(nb, out_len - i);
            const dst = acc[i .. i + max_j];
            const src = b[0..max_j];
            for (dst, src) |*d, bv| d.* +%= av *% bv;
        }
    } else {
        for (b, 0..) |bv, j| {
            if (bv == 0 or j >= out_len) continue;
            const max_i = @min(a.len, out_len - j);
            const dst = acc[j .. j + max_i];
            const src = a[0..max_i];
            for (dst, src) |*d, av| d.* +%= av *% bv;
        }
    }
}

fn convolveDirect(
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    out: []i256,
    stats: InputStats,
) void {
    @memset(out, 0);
    const out_len = out.len;
    if (out_len == 0 or stats.nnz_a == 0 or stats.nnz_b == 0) return;

    const nb = b.len;
    const fits_i64 = stats.bound <= @as(u256, std.math.maxInt(i64));
    const fits_i128 = stats.bound <= @as(u256, std.math.maxInt(i128));

    if (mode == .cyclic) {
        for (a, 0..) |av, i| {
            if (av == 0) continue;
            const a128: i128 = av;
            for (b, 0..) |bv, j| {
                if (bv == 0) continue;
                const pos = (i + j) % out_len;
                out[pos] += a128 * @as(i128, bv);
            }
        }
        return;
    }

    if (fits_i64 and mode == .linear) {
        var buf_stack: [4096]i64 = undefined;
        const use_stack = out_len <= buf_stack.len;
        const acc = if (use_stack) buf_stack[0..out_len] else alloc.alloc(i64, out_len) catch {
            for (a, 0..) |av, i| {
                if (av == 0) continue;
                const max_j = @min(nb, out_len -| i);
                for (0..max_j) |j| out[i + j] += @as(i128, av) * @as(i128, b[j]);
            }
            return;
        };
        defer if (!use_stack) alloc.free(acc);
        convolveDirectI64Buf(a, b, acc, stats);
        for (acc, 0..) |v, idx| out[idx] = v;
        return;
    }

    if (fits_i128 and mode == .linear) {
        var buf_stack: [2048]i128 = undefined;
        const use_stack = out_len <= buf_stack.len;
        const acc = if (use_stack) buf_stack[0..out_len] else alloc.alloc(i128, out_len) catch null;
        if (acc) |buf| {
            defer if (!use_stack) alloc.free(buf);
            @memset(buf, 0);
            for (a, 0..) |av, i| {
                if (av == 0 or i >= out_len) continue;
                const a128: i128 = av;
                const max_j = @min(nb, out_len - i);
                const dst = buf[i .. i + max_j];
                const src = b[0..max_j];
                for (dst, src) |*d, bv| d.* += a128 * @as(i128, bv);
            }
            for (buf, 0..) |v, idx| out[idx] = v;
            return;
        }
    }

    if (mode == .correlate) {
        for (a, 0..) |av, i| {
            if (av == 0) continue;
            const a128: i128 = av;
            for (0..nb) |k| {
                const pos = i + k;
                if (pos >= out_len) break;
                const bv = b[nb - 1 - k];
                out[pos] += a128 * @as(i128, bv);
            }
        }
        return;
    }

    for (a, 0..) |av, i| {
        if (av == 0 or i >= out_len) continue;
        const a128: i128 = av;
        const max_j = @min(nb, out_len - i);
        for (0..max_j) |j| {
            out[i + j] += a128 * @as(i128, b[j]);
        }
    }
}

// =========================================================================
// Exact Karatsuba Convolution (single-scratch arena, i128 / i256)
// =========================================================================

const KARATSUBA_BASE: usize = 48;

fn karatsubaRecI128(a: []const i128, b: []const i128, out: []i128, scratch: []i128) void {
    const na = a.len;
    const nb = b.len;
    const out_len = na + nb - 1;
    @memset(out[0..out_len], 0);
    if (na == 0 or nb == 0) return;

    if (na <= KARATSUBA_BASE or nb <= KARATSUBA_BASE) {
        for (a, 0..) |av, i| {
            if (av == 0) continue;
            for (b, 0..) |bv, j| {
                out[i + j] += av * bv;
            }
        }
        return;
    }

    // Handle highly unbalanced inputs by splitting the longer operand
    if (na >= nb * 2) {
        const mid = nb;
        karatsubaRecI128(a[0..mid], b, out[0 .. mid + nb - 1], scratch);
        const hi_len = (na - mid) + nb - 1;
        const hi_out = scratch[0..hi_len];
        karatsubaRecI128(a[mid..], b, hi_out, scratch[hi_len..]);
        for (hi_out, 0..) |v, i| out[mid + i] += v;
        return;
    }
    if (nb >= na * 2) {
        karatsubaRecI128(b, a, out, scratch);
        return;
    }

    const m = (@max(na, nb) + 1) / 2;
    const a0 = a[0..@min(m, na)];
    const a1 = if (na > m) a[m..] else a[na..na];
    const b0 = b[0..@min(m, nb)];
    const b1 = if (nb > m) b[m..] else b[nb..nb];

    // z0 = a0 * b0
    const z0_len = a0.len + b0.len - 1;
    karatsubaRecI128(a0, b0, out[0..z0_len], scratch);

    // z2 = a1 * b1
    if (a1.len > 0 and b1.len > 0) {
        const z2_len = a1.len + b1.len - 1;
        const z2 = scratch[0..z2_len];
        const next_s = scratch[z2_len..];
        karatsubaRecI128(a1, b1, z2, next_s);

        // sa = a0 + a1, sb = b0 + b1
        const sa_len = @max(a0.len, a1.len);
        const sb_len = @max(b0.len, b1.len);
        const sa = next_s[0..sa_len];
        const sb = next_s[sa_len .. sa_len + sb_len];
        const z1_len = sa_len + sb_len - 1;
        const z1 = next_s[sa_len + sb_len .. sa_len + sb_len + z1_len];
        const rec_s = next_s[sa_len + sb_len + z1_len ..];

        for (0..sa_len) |i| {
            sa[i] = (if (i < a0.len) a0[i] else 0) + (if (i < a1.len) a1[i] else 0);
        }
        for (0..sb_len) |i| {
            sb[i] = (if (i < b0.len) b0[i] else 0) + (if (i < b1.len) b1[i] else 0);
        }
        karatsubaRecI128(sa, sb, z1, rec_s);

        // z1 = z1 - z0 - z2
        for (0..z0_len) |i| z1[i] -= out[i];
        for (0..z2_len) |i| z1[i] -= z2[i];

        // Combine: out += z1 * x^m + z2 * x^(2m)
        for (0..z1_len) |i| out[m + i] += z1[i];
        for (0..z2_len) |i| out[2 * m + i] += z2[i];
    } else if (a1.len > 0) {
        const z_len = a1.len + b0.len - 1;
        const tmp = scratch[0..z_len];
        karatsubaRecI128(a1, b0, tmp, scratch[z_len..]);
        for (0..z_len) |i| out[m + i] += tmp[i];
    } else if (b1.len > 0) {
        const z_len = a0.len + b1.len - 1;
        const tmp = scratch[0..z_len];
        karatsubaRecI128(a0, b1, tmp, scratch[z_len..]);
        for (0..z_len) |i| out[m + i] += tmp[i];
    }
}

fn convolveKaratsuba(
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    out: []i256,
    stats: InputStats,
) !void {
    // Ensure intermediate sums in Karatsuba cannot overflow i128:
    // Each recursive level can double coefficient magnitudes; for n <= 2^18 and
    // inputs up to ~2^45 (bound <= 2^105), i128 is safe. Otherwise fall back to NTT/direct.
    const max_val: u128 = @max(stats.max_a, stats.max_b);
    if (max_val > (@as(u128, 1) << 44) or @max(a.len, b.len) > 262144) {
        return convolveMultiPrimeNtt(.shoup_r4_simd, a, b, mode, out, stats);
    }

    const full_len = a.len + b.len - 1;
    const n_max = @max(a.len, b.len);
    const a128 = try alloc.alloc(i128, a.len);
    defer alloc.free(a128);
    const b128 = try alloc.alloc(i128, b.len);
    defer alloc.free(b128);
    const full_out = try alloc.alloc(i128, full_len);
    defer alloc.free(full_out);
    const scratch = try alloc.alloc(i128, 8 * n_max + 256);
    defer alloc.free(scratch);

    for (a, 0..) |v, i| a128[i] = v;
    if (mode == .correlate) {
        for (0..b.len) |i| b128[i] = b[b.len - 1 - i];
    } else {
        for (b, 0..) |v, i| b128[i] = v;
    }

    karatsubaRecI128(a128, b128, full_out, scratch);

    @memset(out, 0);
    if (mode == .cyclic) {
        for (full_out, 0..) |v, i| out[i % out.len] += v;
    } else {
        const copy_len = @min(full_len, out.len);
        for (0..copy_len) |i| out[i] = full_out[i];
    }
}

// =========================================================================
// Pure-Zig Kronecker Substitution (bit-packed u64 limbs + Karatsuba limb mul)
// =========================================================================

fn limbsAddTo(dst: []u64, src: []const u64) void {
    var carry: u128 = 0;
    for (0..src.len) |i| {
        const s = @as(u128, dst[i]) + @as(u128, src[i]) + carry;
        dst[i] = @truncate(s);
        carry = s >> 64;
    }
    var i = src.len;
    while (carry != 0 and i < dst.len) : (i += 1) {
        const s = @as(u128, dst[i]) + carry;
        dst[i] = @truncate(s);
        carry = s >> 64;
    }
}

fn limbsSubFrom(dst: []u64, src: []const u64) void {
    var borrow: i128 = 0;
    for (0..src.len) |i| {
        const d = @as(i128, dst[i]) - @as(i128, src[i]) - borrow;
        if (d < 0) {
            dst[i] = @truncate(@as(u128, @bitCast(d + (@as(i128, 1) << 64))));
            borrow = 1;
        } else {
            dst[i] = @truncate(@as(u128, @bitCast(d)));
            borrow = 0;
        }
    }
    var i = src.len;
    while (borrow != 0 and i < dst.len) : (i += 1) {
        if (dst[i] == 0) {
            dst[i] = std.math.maxInt(u64);
        } else {
            dst[i] -= 1;
            borrow = 0;
        }
    }
}

fn limbsMulKaratsuba(a: []const u64, b: []const u64, out: []u64, scratch: []u64) void {
    const na = a.len;
    const nb = b.len;
    @memset(out[0 .. na + nb], 0);
    if (na == 0 or nb == 0) return;

    if (na <= 32 or nb <= 32) {
        for (a, 0..) |av, i| {
            if (av == 0) continue;
            var carry: u128 = 0;
            for (b, 0..) |bv, j| {
                const prod = @as(u128, av) * @as(u128, bv) + @as(u128, out[i + j]) + carry;
                out[i + j] = @truncate(prod);
                carry = prod >> 64;
            }
            out[i + nb] +%= @truncate(carry);
        }
        return;
    }

    if (na >= nb * 2) {
        limbsMulKaratsuba(a[0..nb], b, out[0 .. 2 * nb], scratch);
        const hi_len = (na - nb) + nb;
        const hi = scratch[0..hi_len];
        limbsMulKaratsuba(a[nb..], b, hi, scratch[hi_len..]);
        limbsAddTo(out[nb..], hi);
        return;
    }
    if (nb >= na * 2) {
        limbsMulKaratsuba(b, a, out, scratch);
        return;
    }

    const m = (@max(na, nb) + 1) / 2;
    const a0 = a[0..@min(m, na)];
    const a1 = if (na > m) a[m..] else a[na..na];
    const b0 = b[0..@min(m, nb)];
    const b1 = if (nb > m) b[m..] else b[nb..nb];

    const z0_len = a0.len + b0.len;
    limbsMulKaratsuba(a0, b0, out[0..z0_len], scratch);

    if (a1.len > 0 and b1.len > 0) {
        const z2_len = a1.len + b1.len;
        const z2 = scratch[0..z2_len];
        const next_s = scratch[z2_len..];
        limbsMulKaratsuba(a1, b1, z2, next_s);

        const sa_len = @max(a0.len, a1.len) + 1;
        const sb_len = @max(b0.len, b1.len) + 1;
        const sa = next_s[0..sa_len];
        const sb = next_s[sa_len .. sa_len + sb_len];
        const z1_len = sa_len + sb_len;
        const z1 = next_s[sa_len + sb_len .. sa_len + sb_len + z1_len];
        const rec_s = next_s[sa_len + sb_len + z1_len ..];

        @memset(sa, 0);
        @memcpy(sa[0..a0.len], a0);
        limbsAddTo(sa, a1);
        @memset(sb, 0);
        @memcpy(sb[0..b0.len], b0);
        limbsAddTo(sb, b1);

        const sa_trim = if (sa[sa_len - 1] == 0) sa[0 .. sa_len - 1] else sa;
        const sb_trim = if (sb[sb_len - 1] == 0) sb[0 .. sb_len - 1] else sb;
        const z1_actual = sa_trim.len + sb_trim.len;
        limbsMulKaratsuba(sa_trim, sb_trim, z1[0..z1_actual], rec_s);
        limbsSubFrom(z1[0..z1_actual], out[0..z0_len]);
        limbsSubFrom(z1[0..z1_actual], z2);

        limbsAddTo(out[m..], z1[0..z1_actual]);
        limbsAddTo(out[2 * m ..], z2);
    } else if (a1.len > 0) {
        const tmp = scratch[0 .. a1.len + b0.len];
        limbsMulKaratsuba(a1, b0, tmp, scratch[a1.len + b0.len ..]);
        limbsAddTo(out[m..], tmp);
    } else if (b1.len > 0) {
        const tmp = scratch[0 .. a0.len + b1.len];
        limbsMulKaratsuba(a0, b1, tmp, scratch[a0.len + b1.len ..]);
        limbsAddTo(out[m..], tmp);
    }
}

fn packPolySigned(poly: []const i64, rev: bool, word_bits: usize, out_limbs: []u64) i8 {
    // Determine sign of highest non-zero term so packed integer is always >= 0!
    var lead_sign: i8 = 0;
    var i: usize = poly.len;
    while (i > 0) {
        i -= 1;
        const v = if (rev) poly[poly.len - 1 - i] else poly[i];
        if (v != 0) {
            lead_sign = if (v < 0) -1 else 1;
            break;
        }
    }
    @memset(out_limbs, 0);
    if (lead_sign == 0) return 0;

    // Pack sum_{k=0..len-1} (lead_sign * coeff[k]) * 2^(k * word_bits)
    var borrow: i128 = 0;
    for (0..poly.len) |k| {
        const raw = if (rev) poly[poly.len - 1 - k] else poly[k];
        var val: i128 = @as(i128, raw) * @as(i128, lead_sign) - borrow;
        if (val < 0) {
            // Borrow 1 from next slot: add 2^word_bits
            const shift_amt: u7 = @intCast(word_bits);
            val += (@as(i128, 1) << shift_amt);
            borrow = 1;
        } else {
            borrow = 0;
        }
        const uval: u128 = @intCast(val);
        const bit_pos = k * word_bits;
        const limb_idx = bit_pos >> 6;
        const bit_off: u6 = @intCast(bit_pos & 63);
        const lo: u64 = @truncate(uval << bit_off);
        const hi: u64 = if (bit_off == 0) @truncate(uval >> 64) else @truncate(uval >> (@as(u7, 64) - bit_off));
        const hi2: u64 = if (bit_off == 0) 0 else @truncate(uval >> @as(u7, @intCast(128 - @as(u8, bit_off))));
        var add_buf = [3]u64{ lo, hi, hi2 };
        const add_len: usize = if (hi2 != 0) 3 else if (hi != 0) 2 else 1;
        limbsAddTo(out_limbs[limb_idx..], add_buf[0..add_len]);
    }
    return lead_sign;
}

fn convolveKronecker(
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    out: []i256,
    stats: InputStats,
) !void {
    @memset(out, 0);
    if (out.len == 0 or stats.nnz_a == 0 or stats.nnz_b == 0) return;

    // Bit width W per packed coefficient: 2^W > 2 * bound (for signed) or > bound (unsigned)
    const threshold: u256 = if (stats.has_neg) stats.bound * 2 + 1 else stats.bound + 1;
    var word_bits: usize = 1;
    var cap: u256 = 2;
    while (cap <= threshold) {
        cap <<= 1;
        word_bits += 1;
    }
    // Our 128-bit single-slot unpack supports word_bits <= 126; fall back to NTT if wider
    if (word_bits > 126) {
        return convolveMultiPrimeNtt(.shoup_r4_simd, a, b, mode, out, stats);
    }

    const full_len = a.len + b.len - 1;
    const limbs_a = (a.len * word_bits + 127) / 64 + 2;
    const limbs_b = (b.len * word_bits + 127) / 64 + 2;
    const la = try alloc.alloc(u64, limbs_a);
    defer alloc.free(la);
    const lb = try alloc.alloc(u64, limbs_b);
    defer alloc.free(lb);
    const lprod = try alloc.alloc(u64, limbs_a + limbs_b);
    defer alloc.free(lprod);
    const scratch = try alloc.alloc(u64, 8 * @max(limbs_a, limbs_b) + 256);
    defer alloc.free(scratch);

    const sa = packPolySigned(a, false, word_bits, la);
    const sb = packPolySigned(b, mode == .correlate, word_bits, lb);
    if (sa == 0 or sb == 0) return;

    // Trim leading zeros
    var trim_a = limbs_a;
    while (trim_a > 1 and la[trim_a - 1] == 0) trim_a -= 1;
    var trim_b = limbs_b;
    while (trim_b > 1 and lb[trim_b - 1] == 0) trim_b -= 1;

    limbsMulKaratsuba(la[0..trim_a], lb[0..trim_b], lprod[0 .. trim_a + trim_b], scratch);
    @memset(lprod[trim_a + trim_b ..], 0);

    const sign_mul: i256 = @as(i256, sa) * @as(i256, sb);
    const shift_w: u8 = @intCast(word_bits);
    const mask: u256 = (@as(u256, 1) << shift_w) - 1;
    const half: u256 = if (stats.has_neg) (@as(u256, 1) << @intCast(word_bits - 1)) else (@as(u256, 1) << shift_w);
    const base: u256 = @as(u256, 1) << shift_w;

    var borrow: u256 = 0;
    for (0..full_len) |k| {
        const bit_pos = k * word_bits;
        const limb_idx = bit_pos >> 6;
        const bit_off: u8 = @intCast(bit_pos & 63);
        // Extract up to 3 consecutive u64 limbs starting at limb_idx
        var raw: u256 = 0;
        if (limb_idx < lprod.len) raw |= @as(u256, lprod[limb_idx]);
        if (limb_idx + 1 < lprod.len) raw |= @as(u256, lprod[limb_idx + 1]) << 64;
        if (limb_idx + 2 < lprod.len) raw |= @as(u256, lprod[limb_idx + 2]) << 128;
        const coeff = ((raw >> bit_off) & mask) + borrow;
        var signed_val: i256 = undefined;
        if (stats.has_neg and coeff >= half) {
            borrow = 1;
            signed_val = -@as(i256, @intCast(base - coeff));
        } else if (coeff >= base) {
            borrow = 1;
            signed_val = @as(i256, @intCast(coeff - base));
        } else {
            borrow = 0;
            signed_val = @as(i256, @intCast(coeff));
        }
        const final_val = signed_val * sign_mul;
        if (mode == .cyclic) {
            out[k % out.len] += final_val;
        } else if (k < out.len) {
            out[k] = final_val;
        }
    }
}

// =========================================================================
// Multi-Prime NTT Convolution (1..6 primes, optional Overlap-Add)
// =========================================================================

fn nextPow2(x: usize) usize {
    if (x <= 1) return 1;
    return @as(usize, 1) << @intCast(64 - @clz(x - 1));
}

fn convolveMultiPrimeNtt(
    variant: NttVariant,
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    out: []i256,
    stats: InputStats,
) !void {
    @memset(out, 0);
    if (out.len == 0 or stats.nnz_a == 0 or stats.nnz_b == 0) return;
    if (stats.bound_exceeds_crt) return error.BoundExceedsCrtModulus;
    if (a.len > MAX_CONV_LEN or b.len > MAX_CONV_LEN or out.len > MAX_CONV_LEN) return error.TransformTooLarge;

    const full_len = a.len + b.len - 1;
    const n_fft = nextPow2(full_len);
    if (n_fft > (@as(usize, 1) << MAX_NTT_LOG2)) return error.TransformTooLarge;

    const k_primes = stats.num_primes;
    const tmp = try alloc.alloc(u32, n_fft);
    defer alloc.free(tmp);
    const res_bufs = try alloc.alloc(u32, n_fft * k_primes);
    defer alloc.free(res_bufs);

    const correlate = (mode == .correlate);

    inline for (0..NUM_PRIMES) |pi| {
        if (pi < k_primes) {
            const dst = res_bufs[pi * n_fft .. (pi + 1) * n_fft];
            try convolvePrime(pi, variant, a, b, n_fft, correlate, dst, tmp);
        }
    }

    const limit = if (mode == .cyclic) full_len else @min(full_len, out.len);
    reconstructOutput(k_primes, res_bufs, n_fft, limit, mode == .cyclic, stats.has_neg, out);
}

fn convolveMultiPrimeOverlapAdd(
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    out: []i256,
    stats: InputStats,
) !void {
    @memset(out, 0);
    if (out.len == 0 or stats.nnz_a == 0 or stats.nnz_b == 0) return;
    if (stats.bound_exceeds_crt) return error.BoundExceedsCrtModulus;
    if (a.len > MAX_CONV_LEN or b.len > MAX_CONV_LEN or out.len > MAX_CONV_LEN) return error.TransformTooLarge;

    const full_len = a.len + b.len - 1;
    const limit = if (mode == .cyclic) full_len else @min(full_len, out.len);
    const k_primes = stats.num_primes;
    const res_bufs = try alloc.alloc(u32, limit * k_primes);
    defer alloc.free(res_bufs);

    const a_shorter = a.len <= b.len;
    const short = if (a_shorter) a else b;
    const long = if (a_shorter) b else a;
    const rev_short = (mode == .correlate) and !a_shorter;
    const rev_long = (mode == .correlate) and a_shorter;

    inline for (0..NUM_PRIMES) |pi| {
        if (pi < k_primes) {
            const dst = res_bufs[pi * limit .. (pi + 1) * limit];
            try convolvePrimeOverlapAdd(pi, .shoup_r4_simd, short, long, rev_short, rev_long, limit, dst);
        }
    }

    reconstructOutput(k_primes, res_bufs, limit, limit, mode == .cyclic, stats.has_neg, out);
}

fn reconstructOutput(
    k_primes: u8,
    res_bufs: []const u32,
    stride: usize,
    limit: usize,
    cyclic: bool,
    signed: bool,
    out: []i256,
) void {
    switch (k_primes) {
        1 => for (0..limit) |i| {
            const v = crtReconstruct(1, .{res_bufs[i]}, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
        2 => for (0..limit) |i| {
            const v = crtReconstruct(2, .{ res_bufs[i], res_bufs[stride + i] }, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
        3 => for (0..limit) |i| {
            const v = crtReconstruct(3, .{
                res_bufs[i],
                res_bufs[stride + i],
                res_bufs[2 * stride + i],
            }, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
        4 => for (0..limit) |i| {
            const v = crtReconstruct(4, .{
                res_bufs[i],
                res_bufs[stride + i],
                res_bufs[2 * stride + i],
                res_bufs[3 * stride + i],
            }, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
        5 => for (0..limit) |i| {
            const v = crtReconstruct(5, .{
                res_bufs[i],
                res_bufs[stride + i],
                res_bufs[2 * stride + i],
                res_bufs[3 * stride + i],
                res_bufs[4 * stride + i],
            }, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
        else => for (0..limit) |i| {
            const v = crtReconstruct(6, .{
                res_bufs[i],
                res_bufs[stride + i],
                res_bufs[2 * stride + i],
                res_bufs[3 * stride + i],
                res_bufs[4 * stride + i],
                res_bufs[5 * stride + i],
            }, signed);
            if (cyclic) out[i % out.len] += v else out[i] = v;
        },
    }
}

// =========================================================================
// Adaptive Algorithm Selector
// =========================================================================
// Empirically calibrated cost model balancing:
//   - Direct work:      ~ c_dir * nnz_a * nnz_b (very small constant factor, especially in i64)
//   - NTT work:         ~ c_ntt * num_primes * N_fft * log2(N_fft)
//   - Overlap-add work: ~ c_ntt * num_primes * (nl / B) * (2B) * log2(2B)
//   - Karatsuba:        beats direct at medium dense lengths when num_primes >= 3
pub fn selectAlgorithm(stats: InputStats) ConvAlgo {
    if (stats.nnz_a == 0 or stats.nnz_b == 0 or stats.bound_exceeds_crt) return .direct;

    const min_n = @min(stats.na, stats.nb);
    const max_n = @max(stats.na, stats.nb);
    if (min_n < 32 or max_n > MAX_CONV_LEN) return .direct;

    const full_len = stats.na + stats.nb - 1;
    const n_fft = nextPow2(full_len);
    if (n_fft > (@as(usize, 1) << MAX_NTT_LOG2)) return .direct;

    const log_n: u64 = @intCast(@ctz(n_fft));
    // Compact-pair sparse direct runs in O(nnz_a * nnz_b) when both < 15% dense;
    // otherwise outer-skip direct runs in O(min(nnz_a * nb, nnz_b * na)).
    const both_sparse = (stats.nnz_a * 7 < stats.na) and (stats.nnz_b * 7 < stats.nb);
    const direct_ops: u64 = if (both_sparse)
        @as(u64, stats.nnz_a) * @as(u64, stats.nnz_b) * 3 + @as(u64, stats.na + stats.nb)
    else
        @min(@as(u64, stats.nnz_a) * @as(u64, stats.nb), @as(u64, stats.nnz_b) * @as(u64, stats.na));
    const width_factor: u64 = if (stats.bound <= @as(u256, std.math.maxInt(i64))) 1 else if (stats.bound <= @as(u256, std.math.maxInt(i128))) 3 else 6;
    const direct_cost: u64 = direct_ops * width_factor;

    // Check overlap-add vs single NTT for skewed unequal lengths
    const use_ola = (max_n >= 4 * min_n) and (min_n >= 64);
    const ntt_work: u64 = if (use_ola) blk: {
        var b_sz: usize = 64;
        while (b_sz < min_n) b_sz <<= 1;
        const b_fft = b_sz << 1;
        const blocks = (max_n + b_sz - 1) / b_sz;
        const b_log: u64 = @intCast(@ctz(b_fft));
        break :blk @as(u64, stats.num_primes) * @as(u64, blocks) * @as(u64, b_fft) * b_log * 7;
    } else @as(u64, stats.num_primes) * @as(u64, n_fft) * log_n * 8;

    if (direct_cost <= ntt_work) {
        return .direct;
    }

    return if (use_ola) .ntt_overlap_add else .ntt;
}

pub fn convolveExact(
    a: []const i64,
    b: []const i64,
    mode: ConvMode,
    algo_req: ConvAlgo,
    variant: NttVariant,
    out: []i256,
) !ConvAlgo {
    if (out.len == 0) return .direct;
    if (a.len == 0 or b.len == 0) {
        @memset(out, 0);
        return .direct;
    }
    const stats = analyzeInputs(a, b, mode, out.len);
    const chosen = if (algo_req == .auto) selectAlgorithm(stats) else algo_req;
    switch (chosen) {
        .direct => convolveDirect(a, b, mode, out, stats),
        .karatsuba => try convolveKaratsuba(a, b, mode, out, stats),
        .kronecker => try convolveKronecker(a, b, mode, out, stats),
        .ntt => try convolveMultiPrimeNtt(variant, a, b, mode, out, stats),
        .ntt_overlap_add => try convolveMultiPrimeOverlapAdd(a, b, mode, out, stats),
        .auto => unreachable,
    }
    return chosen;
}

// =========================================================================
// C-ABI Exports (used by _epona_core & standalone benchmark harnesses)
// =========================================================================

// Writes exact i256 results split into 4 little-endian u64 limbs per coefficient
// (or directly into i64 when caller knows output fits in i64).
// Returns algorithm ID used (1..5), or negative error code.
pub export fn za_convolve_i64_to_i256_limbs(
    a_ptr: [*]const i64,
    na: usize,
    b_ptr: [*]const i64,
    nb: usize,
    out_limbs: [*]u64, // length 4 * out_len
    out_len: usize,
    mode_raw: u8,
    algo_raw: u8,
    variant_raw: u8,
    out_num_primes: ?*u8,
) c_int {
    if (mode_raw > 2 or algo_raw > 5 or variant_raw > 5) return -1;
    if (na > MAX_CONV_LEN or nb > MAX_CONV_LEN or out_len > MAX_CONV_LEN) return -4;
    const mode: ConvMode = @enumFromInt(mode_raw);
    const algo: ConvAlgo = @enumFromInt(algo_raw);
    const variant: NttVariant = @enumFromInt(variant_raw);
    const a = a_ptr[0..na];
    const b = b_ptr[0..nb];
    if (out_len == 0) return 0;

    const stats = analyzeInputs(a, b, mode, out_len);
    if (out_num_primes) |p| p.* = stats.num_primes;

    const out_buf = alloc.alloc(i256, out_len) catch return -2;
    defer alloc.free(out_buf);

    const chosen = convolveExact(a, b, mode, algo, variant, out_buf) catch return -3;
    for (out_buf, 0..) |v, i| {
        const limbs: [4]u64 = @bitCast(v);
        out_limbs[i * 4 + 0] = limbs[0];
        out_limbs[i * 4 + 1] = limbs[1];
        out_limbs[i * 4 + 2] = limbs[2];
        out_limbs[i * 4 + 3] = limbs[3];
    }
    return @intFromEnum(chosen);
}

// Fast path when result fits in i64 (checked via proven bound before returning).
// Returns:
//   >= 1: algorithm ID used, all results written to out_i64
//   0:    overflows i64 (caller should use za_convolve_i64_to_i256_limbs)
//   < 0:  error
pub export fn za_convolve_i64_fast(
    a_ptr: [*]const i64,
    na: usize,
    b_ptr: [*]const i64,
    nb: usize,
    out_i64: [*]i64,
    out_len: usize,
    mode_raw: u8,
    algo_raw: u8,
    variant_raw: u8,
    out_num_primes: ?*u8,
) c_int {
    if (mode_raw > 2 or algo_raw > 5 or variant_raw > 5) return -1;
    if (na > MAX_CONV_LEN or nb > MAX_CONV_LEN or out_len > MAX_CONV_LEN) return -4;
    const mode: ConvMode = @enumFromInt(mode_raw);
    const algo: ConvAlgo = @enumFromInt(algo_raw);
    const variant: NttVariant = @enumFromInt(variant_raw);
    const a = a_ptr[0..na];
    const b = b_ptr[0..nb];
    if (out_len == 0) return 1;
    if (na == 0 or nb == 0) {
        @memset(out_i64[0..out_len], 0);
        return 1;
    }

    const stats = analyzeInputs(a, b, mode, out_len);
    if (out_num_primes) |p| p.* = stats.num_primes;
    if (stats.bound > @as(u256, std.math.maxInt(i64))) return 0;

    // Dedicated zero-i256-overhead fast paths for i64 direct, 1-prime NTT, and 2-prime NTT!
    const chosen = if (algo == .auto) selectAlgorithm(stats) else algo;
    if (chosen == .direct and mode == .linear) {
        convolveDirectI64Buf(a, b, out_i64[0..out_len], stats);
        return @intFromEnum(chosen);
    }

    if (chosen == .ntt and stats.num_primes <= 2) {
        const full_len = na + nb - 1;
        const n_fft = nextPow2(full_len);
        if (n_fft > (@as(usize, 1) << MAX_NTT_LOG2)) return -3;
        const buf0 = alloc.alloc(u32, n_fft) catch return -2;
        defer alloc.free(buf0);
        const tmp = alloc.alloc(u32, n_fft) catch return -2;
        defer alloc.free(tmp);
        convolvePrime(0, variant, a, b, n_fft, mode == .correlate, buf0, tmp) catch return -3;
        @memset(out_i64[0..out_len], 0);
        const limit = if (mode == .cyclic) full_len else @min(full_len, out_len);
        if (stats.num_primes == 1) {
            const p0: u32 = PRIMES[0].p;
            const half: u32 = p0 / 2;
            if (stats.has_neg) {
                for (0..limit) |i| {
                    const r = buf0[i];
                    const v: i64 = if (r > half) @as(i64, r) - @as(i64, p0) else @as(i64, r);
                    if (mode == .cyclic) out_i64[i % out_len] += v else out_i64[i] = v;
                }
            } else {
                for (0..limit) |i| {
                    const v: i64 = @intCast(buf0[i]);
                    if (mode == .cyclic) out_i64[i % out_len] += v else out_i64[i] = v;
                }
            }
        } else {
            const buf1 = alloc.alloc(u32, n_fft) catch return -2;
            defer alloc.free(buf1);
            convolvePrime(1, variant, a, b, n_fft, mode == .correlate, buf1, tmp) catch return -3;
            const p0: u64 = PRIMES[0].p;
            const p1: u64 = PRIMES[1].p;
            const inv01: u64 = PAIR_INV[0][1];
            const m2: u64 = @intCast(CUM_MOD[1]);
            const half_m2: u64 = m2 / 2;
            for (0..limit) |i| {
                const r0: u64 = buf0[i];
                const r1: u64 = buf1[i];
                const diff = (r1 + p1 - (r0 % p1)) % p1;
                const t1 = (diff * inv01) % p1;
                const x: u64 = r0 + t1 * p0;
                const v: i64 = if (stats.has_neg and x > half_m2)
                    @as(i64, @intCast(x)) - @as(i64, @intCast(m2))
                else
                    @as(i64, @intCast(x));
                if (mode == .cyclic) out_i64[i % out_len] += v else out_i64[i] = v;
            }
        }
        return @intFromEnum(chosen);
    }

    const out_buf = alloc.alloc(i256, out_len) catch return -2;
    defer alloc.free(out_buf);
    _ = convolveExact(a, b, mode, chosen, variant, out_buf) catch return -3;
    for (out_buf, 0..) |v, i| out_i64[i] = @intCast(v);
    return @intFromEnum(chosen);
}

// =========================================================================
// Unit Tests (`zig test native/ntt.zig`)
// =========================================================================

test "prime metadata and modular arithmetic invariants" {
    inline for (PRIMES) |spec| {
        try std.testing.expect(spec.p < (1 << 30));
        try std.testing.expectEqual(@as(u32, 1), modPow(spec.g, spec.p - 1, spec.p));
        try std.testing.expectEqual(spec.p - 1, modPow(spec.g, (spec.p - 1) / 2, spec.p));
        try std.testing.expectEqual(spec.p - 1, barrettMul(spec, spec.img, spec.img));
        try std.testing.expectEqual(@as(u32, 1), barrettMul(spec, spec.img, spec.iimg));

        // Test Shoup on worst-case x = 4P - 1 and w = P - 1
        const x_max: u32 = spec.p * 4 - 1;
        const w_max: u32 = spec.p - 1;
        const ws_max = shoupPrecomp(w_max, spec.p);
        const r = shoupMul(spec, x_max, w_max, ws_max);
        try std.testing.expect(r < spec.p2);
        const expected: u32 = @intCast((@as(u64, x_max) * @as(u64, w_max)) % spec.p);
        try std.testing.expectEqual(expected, shrinkP(spec, r));

        // Test Montgomery round-trip
        const m_a = toMont(spec, 123456789 % spec.p);
        const m_b = toMont(spec, 987654321 % spec.p);
        const m_c = montMulLazy(spec, m_a, m_b);
        const got = montToStrict(spec, m_c);
        const exp_m: u32 = @intCast((@as(u64, 123456789 % spec.p) * @as(u64, 987654321 % spec.p)) % spec.p);
        try std.testing.expectEqual(exp_m, got);
    }
}

test "all 6 NTT variants match direct convolution on even and odd log2 lengths" {
    var prng = std.Random.DefaultPrng.init(42);
    const rng = prng.random();
    const variants = [_]NttVariant{
        .scalar_mod,
        .barrett_r2,
        .montgomery_r2,
        .shoup_r2,
        .shoup_r4,
        .shoup_r4_simd,
    };
    const lengths = [_]usize{ 1, 2, 3, 4, 7, 8, 15, 16, 31, 64, 127, 256, 513 };
    for (lengths) |n| {
        const a = try alloc.alloc(i64, n);
        defer alloc.free(a);
        const b = try alloc.alloc(i64, n);
        defer alloc.free(b);
        for (0..n) |i| {
            a[i] = rng.intRangeAtMost(i64, -500, 500);
            b[i] = rng.intRangeAtMost(i64, -500, 500);
        }
        const out_len = 2 * n - 1;
        const expected = try alloc.alloc(i256, out_len);
        defer alloc.free(expected);
        const actual = try alloc.alloc(i256, out_len);
        defer alloc.free(actual);

        _ = try convolveExact(a, b, .linear, .direct, .shoup_r4_simd, expected);
        for (variants) |v| {
            _ = try convolveExact(a, b, .linear, .ntt, v, actual);
            try std.testing.expectEqualSlices(i256, expected, actual);
        }
        _ = try convolveExact(a, b, .linear, .karatsuba, .shoup_r4_simd, actual);
        try std.testing.expectEqualSlices(i256, expected, actual);
        _ = try convolveExact(a, b, .linear, .kronecker, .shoup_r4_simd, actual);
        try std.testing.expectEqualSlices(i256, expected, actual);
    }
}

test "multi-prime CRT 1..6 primes, extreme signed i64, unequal lengths, truncation, cyclic, correlate, overlap-add" {
    var prng = std.Random.DefaultPrng.init(998244353);
    const rng = prng.random();

    // 1. Extreme signed i64 (requires 5-6 primes!)
    var a_ext: [64]i64 = undefined;
    var b_ext: [45]i64 = undefined;
    for (0..64) |i| a_ext[i] = if (i % 2 == 0) std.math.maxInt(i64) else std.math.minInt(i64);
    for (0..45) |i| b_ext[i] = if (i % 3 == 0) std.math.minInt(i64) else std.math.maxInt(i64) - @as(i64, @intCast(i));

    const out_len = 64 + 45 - 1;
    var exp: [out_len]i256 = undefined;
    var got: [out_len]i256 = undefined;
    const stats = analyzeInputs(&a_ext, &b_ext, .linear, out_len);
    try std.testing.expect(stats.num_primes >= 5);
    _ = try convolveExact(&a_ext, &b_ext, .linear, .direct, .shoup_r4_simd, &exp);
    _ = try convolveExact(&a_ext, &b_ext, .linear, .ntt, .shoup_r4_simd, &got);
    try std.testing.expectEqualSlices(i256, &exp, &got);
    _ = try convolveExact(&a_ext, &b_ext, .linear, .ntt_overlap_add, .shoup_r4_simd, &got);
    try std.testing.expectEqualSlices(i256, &exp, &got);

    // 2. Truncated, zero-padded, cyclic, and cross-correlation modes on unequal lengths
    var a_u: [37]i64 = undefined;
    var b_u: [211]i64 = undefined;
    for (&a_u) |*v| v.* = rng.intRangeAtMost(i64, -1_000_000_000, 1_000_000_000);
    for (&b_u) |*v| v.* = rng.intRangeAtMost(i64, -1_000_000_000, 1_000_000_000);

    // Truncated output (50 < 247)
    var exp_t: [50]i256 = undefined;
    var got_t: [50]i256 = undefined;
    _ = try convolveExact(&a_u, &b_u, .linear, .direct, .shoup_r4_simd, &exp_t);
    _ = try convolveExact(&a_u, &b_u, .linear, .ntt, .shoup_r4_simd, &got_t);
    try std.testing.expectEqualSlices(i256, &exp_t, &got_t);
    _ = try convolveExact(&a_u, &b_u, .linear, .ntt_overlap_add, .shoup_r4_simd, &got_t);
    try std.testing.expectEqualSlices(i256, &exp_t, &got_t);

    // Zero-padded output (300 > 247)
    var exp_p: [300]i256 = undefined;
    var got_p: [300]i256 = undefined;
    _ = try convolveExact(&a_u, &b_u, .linear, .direct, .shoup_r4_simd, &exp_p);
    _ = try convolveExact(&a_u, &b_u, .linear, .ntt, .shoup_r4_simd, &got_p);
    try std.testing.expectEqualSlices(i256, &exp_p, &got_p);

    // Cyclic wrap-around (mod 64)
    var exp_c: [64]i256 = undefined;
    var got_c: [64]i256 = undefined;
    _ = try convolveExact(&a_u, &b_u, .cyclic, .direct, .shoup_r4_simd, &exp_c);
    _ = try convolveExact(&a_u, &b_u, .cyclic, .ntt, .shoup_r4_simd, &got_c);
    try std.testing.expectEqualSlices(i256, &exp_c, &got_c);
    _ = try convolveExact(&a_u, &b_u, .cyclic, .kronecker, .shoup_r4_simd, &got_c);
    try std.testing.expectEqualSlices(i256, &exp_c, &got_c);

    // Cross-correlation
    const corr_len = a_u.len + b_u.len - 1;
    var exp_x: [corr_len]i256 = undefined;
    var got_x: [corr_len]i256 = undefined;
    _ = try convolveExact(&a_u, &b_u, .correlate, .direct, .shoup_r4_simd, &exp_x);
    _ = try convolveExact(&a_u, &b_u, .correlate, .ntt, .shoup_r4_simd, &got_x);
    try std.testing.expectEqualSlices(i256, &exp_x, &got_x);
    _ = try convolveExact(&a_u, &b_u, .correlate, .ntt_overlap_add, .shoup_r4_simd, &got_x);
    try std.testing.expectEqualSlices(i256, &exp_x, &got_x);
    _ = try convolveExact(&a_u, &b_u, .correlate, .kronecker, .shoup_r4_simd, &got_x);
    try std.testing.expectEqualSlices(i256, &exp_x, &got_x);
}

test "ntt: CRT boundary extremes, i64 min, allocation caps, and concurrent TwiddleCache" {
    // 1. Exact CRT reconstruction at signed +/- (M_k - 1)/2 boundaries for k = 1..6
    inline for (1..NUM_PRIMES + 1) |k| {
        const mk = CUM_MOD[k - 1];
        const half: u256 = (mk - 1) / 2;
        const probes = [_]i256{
            0,
            1,
            -1,
            @as(i256, @intCast(half)),
            -@as(i256, @intCast(half)),
            @as(i256, @intCast(half - 1)),
            -@as(i256, @intCast(half - 1)),
        };
        for (probes) |val| {
            var res: [k]u32 = undefined;
            inline for (0..k) |j| {
                const pj: i256 = @intCast(PRIMES[j].p);
                var r = @rem(val, pj);
                if (r < 0) r += pj;
                res[j] = @intCast(r);
            }
            try std.testing.expectEqual(val, crtReconstruct(k, res, true));
        }
    }

    // 2. Signed i64 extremes with cancellation.
    var a_min = [_]i64{std.math.minInt(i64)} ** 64;
    var b_min = [_]i64{std.math.minInt(i64)} ** 64;
    b_min[17] = std.math.maxInt(i64);
    var exp_min: [127]i256 = undefined;
    var got_min: [127]i256 = undefined;
    _ = try convolveExact(&a_min, &b_min, .linear, .direct, .shoup_r4_simd, &exp_min);
    _ = try convolveExact(&a_min, &b_min, .linear, .ntt, .shoup_r4_simd, &got_min);
    try std.testing.expectEqualSlices(i256, &exp_min, &got_min);

    // 3. Explicit allocation limit guard via C-ABI
    var dummy_a = [_]i64{1};
    var dummy_out = [_]i64{0};
    const rc_cap = za_convolve_i64_fast(&dummy_a, MAX_CONV_LEN + 1, &dummy_a, 1, &dummy_out, 1, 0, 0, 5, null);
    try std.testing.expectEqual(@as(c_int, -4), rc_cap);

    // 4. Multi-threaded concurrent TwiddleCache resize stress test (zero UAF/race)
    const Worker = struct {
        fn run(tid: usize) void {
            const sizes = [_]usize{ 64, 512, 4096, 8192, 16384 };
            var prng = std.Random.DefaultPrng.init(0xC0FFEE + tid);
            const r = prng.random();
            for (sizes) |sz| {
                const a = alloc.alloc(i64, sz) catch unreachable;
                defer alloc.free(a);
                const b = alloc.alloc(i64, sz) catch unreachable;
                defer alloc.free(b);
                const out = alloc.alloc(i256, 2 * sz - 1) catch unreachable;
                defer alloc.free(out);
                for (a) |*v| v.* = r.intRangeAtMost(i64, -5000, 5000);
                for (b) |*v| v.* = r.intRangeAtMost(i64, -5000, 5000);
                _ = convolveExact(a, b, .linear, .ntt, .shoup_r4_simd, out) catch unreachable;
                // Spot-check c[0] = a[0] * b[0] and c[last] = a[last] * b[last]
                std.debug.assert(out[0] == @as(i256, a[0]) * @as(i256, b[0]));
                std.debug.assert(out[2 * sz - 2] == @as(i256, a[sz - 1]) * @as(i256, b[sz - 1]));
            }
        }
    };
    var threads: [4]std.Thread = undefined;
    for (0..4) |t| {
        threads[t] = try std.Thread.spawn(.{}, Worker.run, .{t});
    }
    for (threads) |th| th.join();
}


test "trial division, full primitive root orders and independent modular products" {
    var random = std.Random.DefaultPrng.init(20261214);
    inline for (PRIMES) |spec| {
        const p = spec.p;
        var d: u32 = 2;
        var remaining: u32 = p - 1;
        while (d * d <= p) : (d += 1) {
            try std.testing.expect(p % d != 0);
            if (remaining % d != 0) continue;
            try std.testing.expect(modPow(spec.g, (p - 1) / d, p) != 1);
            while (remaining % d == 0) remaining /= d;
        }
        if (remaining > 1) try std.testing.expect(modPow(spec.g, (p - 1) / remaining, p) != 1);
        try std.testing.expectEqual(spec.max_log2, @ctz(p - 1));
        for (0..1024) |_| {
            const a = random.random().uintLessThan(u32, p);
            const b = random.random().uintLessThan(u32, p);
            const expected: u32 = @intCast(@as(u64, a) * b % p);
            try std.testing.expectEqual(expected, barrettMul(spec, a, b));
            try std.testing.expectEqual(expected, montToStrict(spec, montMulLazy(spec, toMont(spec, a), toMont(spec, b))));
            try std.testing.expectEqual(expected, shrinkP(spec, shoupMul(spec, a, b, shoupPrecomp(b, p))));
        }
    }
}

test "auto selection and aggregate retained twiddle bytes" {
    const dense = [_]i64{1} ** 4096;
    var sparse = [_]i64{0} ** 4096;
    sparse[127] = -1;
    try std.testing.expectEqual(ConvAlgo.direct, selectAlgorithm(analyzeInputs(&sparse, &sparse, .linear, 8191)));
    try std.testing.expectEqual(ConvAlgo.direct, selectAlgorithm(analyzeInputs(dense[0..31], &dense, .linear, 4126)));
    try std.testing.expectEqual(ConvAlgo.ntt, selectAlgorithm(analyzeInputs(&dense, &dense, .linear, 8191)));
    try std.testing.expectEqual(ConvAlgo.ntt_overlap_add, selectAlgorithm(analyzeInputs(dense[0..512], &dense, .linear, 4607)));

    var bytes: usize = 0;
    inline for (PRIMES, 0..) |spec, i| {
        var cache = &g_twiddles[i];
        const reader = try cache.acquire(spec, 4096);
        const old = reader.fwd_w[2048];
        const current = try cache.acquire(spec, MAX_CACHED_N);
        try std.testing.expectEqual(old, reader.fwd_w[2048]);
        reader.release();
        current.release();
        const transient = try cache.acquire(spec, 2 * MAX_CACHED_N);
        try std.testing.expect(transient != cache.current.?);
        transient.release();
        const t = cache.current.?;
        bytes += @sizeOf(TwiddleTable);
        inline for (std.meta.fields(TwiddleTable)) |field| {
            if (field.type == []u32) bytes += @field(t.*, field.name).len * @sizeOf(u32);
        }
        try std.testing.expectEqual(@as(usize, 1), t.refcount.load(.acquire));
        cache.current = null;
        t.release();
    }
    std.debug.print("retained at high water = {d} bytes\n", .{bytes});
    try std.testing.expectEqual(48 * 1024 * 1024 + NUM_PRIMES * @sizeOf(TwiddleTable), bytes);
}
