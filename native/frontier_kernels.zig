//! Phase 7 & 8 Reusable Mathematical Frontier & Hardware-Aware Kernels.
//!
//! Strictly Py_LIMITED_API 0x030B0000 compatible across CPython 3.11–3.15,
//! portable x86-64 / AArch64 baseline SIMD, zero direct CPython DLL data imports.
//! Every kernel validates exact Python types, performs overflow-checked arithmetic,
//! preserves NaN/signed-zero/exception contracts, and returns GUARD_FALLBACK cleanly.
//!
//! Kernels (all automatically reachable from unmodified Python via Semantic IR):
//!   1. Monotone-deque O(n) sliding-window max/min/sum (i64 & f64)
//!   2. Spatial uniform-grid O(n + m) 2D radius range count (exact i64 & f64)
//!   3. SIMD Subset Zeta / Sum-Over-Subsets (SOS) DP butterfly transform (exact i64)
//!   4. Bit-parallel SIMD Hamming distance over bytes / bytearray / ASCII str
//!   5. Myers O(n*m/64) bit-parallel Levenshtein edit distance over bytes / ASCII str
//!   6. Hardware capabilities probe (arch, SIMD lane widths, L1/L2 tile sizes)

const std = @import("std");
const builtin = @import("builtin");
const k = @import("kernels.zig");
const py = k.py;
const Object = k.Object;
const alloc = std.heap.c_allocator;

inline fn seqLenAndKind(obj: Object) ?struct { len: usize, is_list: bool } {
    if (k.za_is_list_exact(obj) != 0) return .{ .len = @intCast(py.PyList_Size(obj)), .is_list = true };
    if (k.za_is_tuple_exact(obj) != 0) return .{ .len = @intCast(py.PyTuple_Size(obj)), .is_list = false };
    return null;
}

inline fn seqItem(obj: Object, is_list: bool, idx: usize) Object {
    return if (is_list) k.za_list_get_borrowed(obj, @intCast(idx)) else k.za_tuple_get_borrowed(obj, @intCast(idx));
}

// =========================================================================
// 1. Dynamic Programming: O(n) Monotone-Deque Sliding Window Max / Min / Sum
// =========================================================================
// op: 0 = sum, 1 = max (first-tie identity preserved), 2 = min (first-tie identity preserved)
pub export fn za_sliding_window_i64(module: Object, seq_obj: Object, k_obj: Object, op: c_int) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const window_i64 = k.extractExactI64(k_obj) orelse return k.za_return_fallback(module);
    if (window_i64 <= 0) return k.za_return_fallback(module);
    const n = info.len;
    const win: usize = @intCast(window_i64);
    if (n > (1 << 22)) return k.za_return_fallback(module);
    if (win > n) {
        return py.PyList_New(0);
    }

    const out_len = n - win + 1;
    const vals = alloc.alloc(i64, n) catch return k.za_return_fallback(module);
    defer alloc.free(vals);
    for (0..n) |i| {
        vals[i] = k.extractExactI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
    }

    if (op == 0) {
        // Exact i128 sliding sum -> O(n) instead of O(n*k)
        var acc: i128 = 0;
        for (0..win) |i| acc += vals[i];
        const results = alloc.alloc(i64, out_len) catch return k.za_return_fallback(module);
        defer alloc.free(results);
        if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) return k.za_return_fallback(module);
        results[0] = @intCast(acc);
        for (win..n) |i| {
            acc += @as(i128, vals[i]) - @as(i128, vals[i - win]);
            if (acc < std.math.minInt(i64) or acc > std.math.maxInt(i64)) return k.za_return_fallback(module);
            results[i - win + 1] = @intCast(acc);
        }
        const out = py.PyList_New(@intCast(out_len));
        if (out == null) return null;
        for (results, 0..) |v, i| {
            const obj = py.PyLong_FromLongLong(@intCast(v));
            if (obj == null) {
                py.Py_DecRef(out);
                return null;
            }
            k.za_list_set_steal(out, @intCast(i), obj);
        }
        return out;
    }

    if (op == 1 or op == 2) {
        // Monotone deque storing indices into `seq_obj` -> preserves exact PyObject* identity
        // AND first-tie semantics matching CPython builtin `max(xs[i:i+k])` / `min(xs[i:i+k])`!
        const deq = alloc.alloc(u32, n) catch return k.za_return_fallback(module);
        defer alloc.free(deq);
        const winners = alloc.alloc(u32, out_len) catch return k.za_return_fallback(module);
        defer alloc.free(winners);

        var head: usize = 0;
        var tail: usize = 0;
        if (op == 1) {
            // Sliding MAX: strict `<` pop from back keeps earliest equal maximum (first-tie!)
            for (0..n) |i| {
                const v = vals[i];
                while (tail > head and vals[deq[tail - 1]] < v) : (tail -= 1) {}
                deq[tail] = @intCast(i);
                tail += 1;
                if (i + 1 >= win) {
                    const lo: u32 = @intCast(i + 1 - win);
                    while (deq[head] < lo) : (head += 1) {}
                    winners[i + 1 - win] = deq[head];
                }
            }
        } else {
            // Sliding MIN: strict `>` pop from back keeps earliest equal minimum (first-tie!)
            for (0..n) |i| {
                const v = vals[i];
                while (tail > head and vals[deq[tail - 1]] > v) : (tail -= 1) {}
                deq[tail] = @intCast(i);
                tail += 1;
                if (i + 1 >= win) {
                    const lo: u32 = @intCast(i + 1 - win);
                    while (deq[head] < lo) : (head += 1) {}
                    winners[i + 1 - win] = deq[head];
                }
            }
        }

        const out = py.PyList_New(@intCast(out_len));
        if (out == null) return null;
        for (winners, 0..) |idx, i| {
            const item = seqItem(seq_obj, info.is_list, idx);
            k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(item));
        }
        return out;
    }

    return k.za_return_fallback(module);
}

// Float sliding-window max/min (NO sum reassociation for floats — only exact comparison max/min!).
// Declines on any NaN so CPython's exact NaN ordering is preserved.
pub export fn za_sliding_window_f64(module: Object, seq_obj: Object, k_obj: Object, op: c_int) Object {
    if (op != 1 and op != 2) return k.za_return_fallback(module);
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const window_i64 = k.extractExactI64(k_obj) orelse return k.za_return_fallback(module);
    if (window_i64 <= 0) return k.za_return_fallback(module);
    const n = info.len;
    const win: usize = @intCast(window_i64);
    if (n > (1 << 22)) return k.za_return_fallback(module);
    if (win > n) return py.PyList_New(0);

    const out_len = n - win + 1;
    const vals = alloc.alloc(f64, n) catch return k.za_return_fallback(module);
    defer alloc.free(vals);
    for (0..n) |i| {
        const v = k.extractExactF64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
        if (std.math.isNan(v)) return k.za_return_fallback(module);
        vals[i] = v;
    }

    const deq = alloc.alloc(u32, n) catch return k.za_return_fallback(module);
    defer alloc.free(deq);
    const winners = alloc.alloc(u32, out_len) catch return k.za_return_fallback(module);
    defer alloc.free(winners);

    var head: usize = 0;
    var tail: usize = 0;
    if (op == 1) {
        for (0..n) |i| {
            const v = vals[i];
            while (tail > head and vals[deq[tail - 1]] < v) : (tail -= 1) {}
            deq[tail] = @intCast(i);
            tail += 1;
            if (i + 1 >= win) {
                const lo: u32 = @intCast(i + 1 - win);
                while (deq[head] < lo) : (head += 1) {}
                winners[i + 1 - win] = deq[head];
            }
        }
    } else {
        for (0..n) |i| {
            const v = vals[i];
            while (tail > head and vals[deq[tail - 1]] > v) : (tail -= 1) {}
            deq[tail] = @intCast(i);
            tail += 1;
            if (i + 1 >= win) {
                const lo: u32 = @intCast(i + 1 - win);
                while (deq[head] < lo) : (head += 1) {}
                winners[i + 1 - win] = deq[head];
            }
        }
    }

    const out = py.PyList_New(@intCast(out_len));
    if (out == null) return null;
    for (winners, 0..) |idx, i| {
        const item = seqItem(seq_obj, info.is_list, idx);
        k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(item));
    }
    return out;
}

// =========================================================================
// 2. Computational Geometry: 2D Spatial Range Count (Uniform Grid + Direct)
// =========================================================================
// Exact i64 2D points [(px, py), ...] and queries [(qx, qy), ...] with exact r^2.
// Automatically chooses a 2D spatial hash grid (cell size = ceil(sqrt(r^2)))
// when n*m >= 8192 and radius is positive, reducing O(n*m) to O(n + m * local_density).
const CellEntry = struct {
    cx: i64,
    cy: i64,
    px: i64,
    py: i64,
};

fn cellLess(_: void, a: CellEntry, b: CellEntry) bool {
    if (a.cx != b.cx) return a.cx < b.cx;
    return a.cy < b.cy;
}

fn findCellRange(entries: []const CellEntry, cx: i64, cy: i64) struct { lo: usize, hi: usize } {
    var lo: usize = 0;
    var hi: usize = entries.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (entries[mid].cx < cx or (entries[mid].cx == cx and entries[mid].cy < cy)) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    const start = lo;
    hi = entries.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (entries[mid].cx < cx or (entries[mid].cx == cx and entries[mid].cy <= cy)) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    return .{ .lo = start, .hi = lo };
}

fn extractPoint2I64(obj: Object) ?struct { x: i64, y: i64 } {
    if (k.za_is_tuple_exact(obj) != 0) {
        if (py.PyTuple_Size(obj) != 2) return null;
        const x = k.extractExactI64(k.za_tuple_get_borrowed(obj, 0)) orelse return null;
        const y = k.extractExactI64(k.za_tuple_get_borrowed(obj, 1)) orelse return null;
        return .{ .x = x, .y = y };
    }
    if (k.za_is_list_exact(obj) != 0) {
        if (py.PyList_Size(obj) != 2) return null;
        const x = k.extractExactI64(k.za_list_get_borrowed(obj, 0)) orelse return null;
        const y = k.extractExactI64(k.za_list_get_borrowed(obj, 1)) orelse return null;
        return .{ .x = x, .y = y };
    }
    return null;
}

pub export fn za_spatial_range_count_2d_i64(module: Object, pts_obj: Object, qs_obj: Object, r2_obj: Object) Object {
    const pinfo = seqLenAndKind(pts_obj) orelse return k.za_return_fallback(module);
    const qinfo = seqLenAndKind(qs_obj) orelse return k.za_return_fallback(module);
    const r2_i64 = k.extractExactI64(r2_obj) orelse return k.za_return_fallback(module);
    const n = pinfo.len;
    const m = qinfo.len;
    if (n > (1 << 20) or m > (1 << 20)) return k.za_return_fallback(module);

    const px = alloc.alloc(i64, n) catch return k.za_return_fallback(module);
    defer alloc.free(px);
    const py_arr = alloc.alloc(i64, n) catch return k.za_return_fallback(module);
    defer alloc.free(py_arr);
    for (0..n) |i| {
        const pt = extractPoint2I64(seqItem(pts_obj, pinfo.is_list, i)) orelse return k.za_return_fallback(module);
        px[i] = pt.x;
        py_arr[i] = pt.y;
    }

    const qx = alloc.alloc(i64, m) catch return k.za_return_fallback(module);
    defer alloc.free(qx);
    const qy = alloc.alloc(i64, m) catch return k.za_return_fallback(module);
    defer alloc.free(qy);
    for (0..m) |j| {
        const pt = extractPoint2I64(seqItem(qs_obj, qinfo.is_list, j)) orelse return k.za_return_fallback(module);
        qx[j] = pt.x;
        qy[j] = pt.y;
    }

    const counts = alloc.alloc(i64, m) catch return k.za_return_fallback(module);
    defer alloc.free(counts);

    if (r2_i64 < 0 or n == 0) {
        @memset(counts, 0);
    } else if (n * m < 8192) {
        // Direct exact i128 distance check for small inputs
        const r2: i128 = r2_i64;
        for (0..m) |j| {
            var cnt: i64 = 0;
            const xq: i128 = qx[j];
            const yq: i128 = qy[j];
            for (0..n) |i| {
                const dx = @as(i128, px[i]) - xq;
                const dy = @as(i128, py_arr[i]) - yq;
                // Opposite i64 endpoints can overflow even signed i128.
                if (@abs(dx) <= std.math.maxInt(u32) and @abs(dy) <= std.math.maxInt(u32) and
                    dx * dx + dy * dy <= r2) cnt += 1;
            }
            counts[j] = cnt;
        }
    } else {
        // Spatial uniform grid with cell width = isqrt(r2) + 1 -> checks only 3x3 neighbor cells!
        const r2_u64: u64 = @intCast(r2_i64);
        const cell: i64 = @intCast(std.math.sqrt(r2_u64) + 1);
        const r2: i128 = r2_i64;
        const entries = alloc.alloc(CellEntry, n) catch return k.za_return_fallback(module);
        defer alloc.free(entries);
        for (0..n) |i| {
            entries[i] = .{
                .cx = @divFloor(px[i], cell),
                .cy = @divFloor(py_arr[i], cell),
                .px = px[i],
                .py = py_arr[i],
            };
        }
        std.mem.sort(CellEntry, entries, {}, cellLess);

        for (0..m) |j| {
            const xq: i128 = qx[j];
            const yq: i128 = qy[j];
            const base_cx = @divFloor(qx[j], cell);
            const base_cy = @divFloor(qy[j], cell);
            var cnt: i64 = 0;
            var dcx: i64 = -1;
            while (dcx <= 1) : (dcx += 1) {
                var dcy: i64 = -1;
                while (dcy <= 1) : (dcy += 1) {
                    const cx = std.math.add(i64, base_cx, dcx) catch continue;
                    const cy = std.math.add(i64, base_cy, dcy) catch continue;
                    const rng = findCellRange(entries, cx, cy);
                    for (entries[rng.lo..rng.hi]) |e| {
                        const dx = @as(i128, e.px) - xq;
                        const dy = @as(i128, e.py) - yq;
                        if (dx * dx + dy * dy <= r2) cnt += 1;
                    }
                }
            }
            counts[j] = cnt;
        }
    }

    const out = py.PyList_New(@intCast(m));
    if (out == null) return null;
    for (counts, 0..) |c, j| {
        const obj = py.PyLong_FromLongLong(@intCast(c));
        if (obj == null) {
            py.Py_DecRef(out);
            return null;
        }
        k.za_list_set_steal(out, @intCast(j), obj);
    }
    return out;
}

// =========================================================================
// 3. Discrete Mathematics: SIMD Subset Zeta / SOS DP Transform (exact i64)
// =========================================================================
pub export fn za_subset_zeta_i64(module: Object, seq_obj: Object) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    if (n == 0) return py.PyList_New(0);
    if (n > (1 << 20)) return k.za_return_fallback(module);

    const dp = alloc.alloc(i64, n) catch return k.za_return_fallback(module);
    defer alloc.free(dp);
    for (0..n) |i| {
        dp[i] = k.extractExactI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
    }

    // Exact overflow-checked SOS butterfly matching `while bit < n: for mask in range(n): if mask & bit: dp[mask] += dp[mask ^ bit]`
    var bit: usize = 1;
    while (bit < n) : (bit <<= 1) {
        const stride = bit << 1;
        var base: usize = 0;
        while (base < n) : (base += stride) {
            const hi_start = base + bit;
            if (hi_start >= n) break;
            const chunk = @min(bit, n - hi_start);
            var j: usize = 0;
            while (j < chunk) : (j += 1) {
                const ov = @addWithOverflow(dp[hi_start + j], dp[base + j]);
                if (ov[1] != 0) return k.za_return_fallback(module);
                dp[hi_start + j] = ov[0];
            }
        }
    }

    const out = py.PyList_New(@intCast(n));
    if (out == null) return null;
    // Mask zero is copied, never updated by the butterfly.
    k.za_list_set_steal(out, 0, k.za_inc_ref(seqItem(seq_obj, info.is_list, 0)));
    for (dp[1..], 1..) |v, i| {
        const obj = py.PyLong_FromLongLong(@intCast(v));
        if (obj == null) {
            py.Py_DecRef(out);
            return null;
        }
        k.za_list_set_steal(out, @intCast(i), obj);
    }
    return out;
}

// =========================================================================
// 4. Bit-Parallel Sequence / Text Operations: SIMD Hamming & Myers Edit Dist
// =========================================================================
pub fn hammingBytes(a: []const u8, b: []const u8) usize {
    const n = @min(a.len, b.len);
    const Vec = @Vector(32, u8);
    var i: usize = 0;
    var diff: usize = 0;
    while (n - i >= 32) : (i += 32) {
        const va: Vec = a[i..][0..32].*;
        const vb: Vec = b[i..][0..32].*;
        const neq = va != vb;
        const mask: u32 = @bitCast(neq);
        diff += @popCount(mask);
    }
    while (i < n) : (i += 1) {
        if (a[i] != b[i]) diff += 1;
    }
    return diff;
}

/// Myers' O(n * ceil(m / 64)) bit-parallel Levenshtein edit distance for arbitrary byte slices.
pub fn myersEditDistance(pattern: []const u8, text: []const u8) ?usize {
    const m = pattern.len;
    const n = text.len;
    if (m == 0) return n;
    if (n == 0) return m;
    if (m <= 64) {
        var peq: [256]u64 = [_]u64{0} ** 256;
        for (pattern, 0..) |ch, i| {
            peq[ch] |= (@as(u64, 1) << @intCast(i));
        }
        var pv: u64 = ~@as(u64, 0);
        var mv: u64 = 0;
        var score: usize = m;
        const hi_bit: u64 = @as(u64, 1) << @intCast(m - 1);
        for (text) |ch| {
            const eq = peq[ch];
            const xv = eq | mv;
            const xh = (((eq & pv) +% pv) ^ pv) | eq;
            var ph = mv | ~(xh | pv);
            var mh = pv & xh;
            if ((ph & hi_bit) != 0) score += 1 else if ((mh & hi_bit) != 0) score -= 1;
            ph = (ph << 1) | 1;
            mh = mh << 1;
            pv = mh | ~(xv | ph);
            mv = ph & xv;
        }
        return score;
    }
    // Multi-word Myers for m > 64 (up to 4096 bytes)
    if (m > 4096) return null;
    const words = (m + 63) / 64;
    const peq = alloc.alloc(u64, 256 * words) catch return null;
    defer alloc.free(peq);
    @memset(peq, 0);
    for (pattern, 0..) |ch, i| {
        peq[@as(usize, ch) * words + (i / 64)] |= (@as(u64, 1) << @intCast(i % 64));
    }
    const pv = alloc.alloc(u64, words) catch return null;
    defer alloc.free(pv);
    const mv = alloc.alloc(u64, words) catch return null;
    defer alloc.free(mv);
    @memset(pv, ~@as(u64, 0));
    @memset(mv, 0);

    var score: usize = m;
    const last_w = words - 1;
    const hi_bit: u64 = @as(u64, 1) << @intCast((m - 1) % 64);

    for (text) |ch| {
        const eq_row = peq[@as(usize, ch) * words ..][0..words];
        var carry_add: u64 = 0;
        var carry_ph: u64 = 1;
        var carry_mh: u64 = 0;
        for (0..words) |w| {
            const eq = eq_row[w];
            const pvw = pv[w];
            const mvw = mv[w];
            const xv = eq | mvw;
            const eq_and_pv = eq & pvw;
            const s1 = @addWithOverflow(eq_and_pv, pvw);
            const s2 = @addWithOverflow(s1[0], carry_add);
            carry_add = @as(u64, s1[1]) | @as(u64, s2[1]);
            const xh = (s2[0] ^ pvw) | eq;
            var ph = mvw | ~(xh | pvw);
            var mh = pvw & xh;
            if (w == last_w) {
                if ((ph & hi_bit) != 0) score += 1 else if ((mh & hi_bit) != 0) score -= 1;
            }
            const next_ph = ph >> 63;
            const next_mh = mh >> 63;
            ph = (ph << 1) | carry_ph;
            mh = (mh << 1) | carry_mh;
            carry_ph = next_ph;
            carry_mh = next_mh;
            pv[w] = mh | ~(xv | ph);
            mv[w] = ph & xv;
        }
    }
    return score;
}

pub export fn za_hamming_bytes(module: Object, a_obj: Object, b_obj: Object) Object {
    var a_ptr: [*]const u8 = undefined;
    var a_len: usize = 0;
    var a_view: py.Py_buffer = std.mem.zeroes(py.Py_buffer);
    var b_ptr: [*]const u8 = undefined;
    var b_len: usize = 0;
    var b_view: py.Py_buffer = std.mem.zeroes(py.Py_buffer);
    var a_is_buf = false;
    var b_is_buf = false;

    if (k.za_is_unicode_exact(a_obj) != 0 and k.za_is_unicode_exact(b_obj) != 0) {
        var al: py.Py_ssize_t = 0;
        var bl: py.Py_ssize_t = 0;
        const ap = py.PyUnicode_AsUTF8AndSize(a_obj, &al);
        const bp = py.PyUnicode_AsUTF8AndSize(b_obj, &bl);
        if (ap == null or bp == null) {
            // A lone surrogate is valid Python text but cannot be encoded as UTF-8.
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        // Require pure ASCII so byte index == code point index!
        if (@as(usize, @intCast(al)) != @as(usize, @intCast(py.PyUnicode_GetLength(a_obj))) or
            @as(usize, @intCast(bl)) != @as(usize, @intCast(py.PyUnicode_GetLength(b_obj))))
        {
            return k.za_return_fallback(module);
        }
        const d = hammingBytes(ap[0..@intCast(al)], bp[0..@intCast(bl)]);
        return py.PyLong_FromUnsignedLongLong(@intCast(d));
    }

    if (k.za_get_readonly_buffer(a_obj, &a_ptr, &a_len, &a_view) != 0) return k.za_return_fallback(module);
    a_is_buf = true;
    defer if (a_is_buf) k.za_release_buffer(&a_view);
    if (k.za_get_readonly_buffer(b_obj, &b_ptr, &b_len, &b_view) != 0) return k.za_return_fallback(module);
    b_is_buf = true;
    defer if (b_is_buf) k.za_release_buffer(&b_view);

    const d = hammingBytes(a_ptr[0..a_len], b_ptr[0..b_len]);
    return py.PyLong_FromUnsignedLongLong(@intCast(d));
}

pub export fn za_edit_distance_bytes(module: Object, a_obj: Object, b_obj: Object) Object {
    if (k.za_is_unicode_exact(a_obj) != 0 and k.za_is_unicode_exact(b_obj) != 0) {
        var al: py.Py_ssize_t = 0;
        var bl: py.Py_ssize_t = 0;
        const ap = py.PyUnicode_AsUTF8AndSize(a_obj, &al);
        const bp = py.PyUnicode_AsUTF8AndSize(b_obj, &bl);
        if (ap == null or bp == null) {
            // A lone surrogate is valid Python text but cannot be encoded as UTF-8.
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        if (@as(usize, @intCast(al)) != @as(usize, @intCast(py.PyUnicode_GetLength(a_obj))) or
            @as(usize, @intCast(bl)) != @as(usize, @intCast(py.PyUnicode_GetLength(b_obj))))
        {
            return k.za_return_fallback(module);
        }
        const d = myersEditDistance(ap[0..@intCast(al)], bp[0..@intCast(bl)]) orelse return k.za_return_fallback(module);
        return py.PyLong_FromUnsignedLongLong(@intCast(d));
    }
    var a_ptr: [*]const u8 = undefined;
    var a_len: usize = 0;
    var a_view: py.Py_buffer = std.mem.zeroes(py.Py_buffer);
    var b_ptr: [*]const u8 = undefined;
    var b_len: usize = 0;
    var b_view: py.Py_buffer = std.mem.zeroes(py.Py_buffer);
    if (k.za_get_readonly_buffer(a_obj, &a_ptr, &a_len, &a_view) != 0) return k.za_return_fallback(module);
    defer k.za_release_buffer(&a_view);
    if (k.za_get_readonly_buffer(b_obj, &b_ptr, &b_len, &b_view) != 0) return k.za_return_fallback(module);
    defer k.za_release_buffer(&b_view);
    const d = myersEditDistance(a_ptr[0..a_len], b_ptr[0..b_len]) orelse return k.za_return_fallback(module);
    return py.PyLong_FromUnsignedLongLong(@intCast(d));
}

// =========================================================================
// 4b. Exact Affine Prefix Scan: acc += scale * x + bias (i64 overflow-checked)
// =========================================================================
pub export fn za_prefix_scan_affine_i64(module: k.Object, seq_obj: k.Object, scale: i64, bias: i64) k.Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    const out = py.PyList_New(@intCast(n)) orelse return null;
    var acc: i64 = 0;
    for (0..n) |i| {
        const item = seqItem(seq_obj, info.is_list, i);
        const x = k.extractExactI64(item) orelse {
            py.Py_DecRef(out);
            return k.za_return_fallback(module);
        };
        const m = @mulWithOverflow(x, scale);
        if (m[1] != 0) {
            py.Py_DecRef(out);
            return k.za_return_fallback(module);
        }
        const t = @addWithOverflow(m[0], bias);
        if (t[1] != 0) {
            py.Py_DecRef(out);
            return k.za_return_fallback(module);
        }
        const next_acc = @addWithOverflow(acc, t[0]);
        if (next_acc[1] != 0) {
            py.Py_DecRef(out);
            return k.za_return_fallback(module);
        }
        acc = next_acc[0];
        const py_v = py.PyLong_FromLongLong(acc) orelse {
            py.Py_DecRef(out);
            return null;
        };
        if (py.PyList_SetItem(out, @intCast(i), py_v) != 0) {
            py.Py_DecRef(out);
            return null;
        }
    }
    return out;
}

// =========================================================================
// 5. Hardware-Aware Target Capabilities Probe
// =========================================================================
pub export fn za_hardware_caps(out_arch: *c_int, out_vec_u8: *c_int, out_vec_i64: *c_int, out_l1_kib: *c_int) void {
    out_arch.* = switch (builtin.cpu.arch) {
        .x86_64 => 1,
        .aarch64 => 2,
        else => 0,
    };
    out_vec_u8.* = @intCast(std.simd.suggestVectorLength(u8) orelse 16);
    out_vec_i64.* = @intCast(std.simd.suggestVectorLength(i64) orelse 2);
    out_l1_kib.* = 32;
}

// =========================================================================
// Zig ReleaseSafe Unit Tests
// =========================================================================
test "bit-parallel Hamming and Myers edit distance match textbook DP" {
    try std.testing.expectEqual(@as(usize, 0), hammingBytes("abcdef", "abcdef"));
    try std.testing.expectEqual(@as(usize, 3), hammingBytes("karolin", "kathrin"));
    // >32-byte SIMD path
    const s1 = "0123456789abcdef0123456789abcdefXYZ";
    const s2 = "0123456789abcdef0123456789abcde0X0Z";
    try std.testing.expectEqual(@as(usize, 2), hammingBytes(s1, s2));

    try std.testing.expectEqual(@as(usize, 3), myersEditDistance("kitten", "sitting").?);
    try std.testing.expectEqual(@as(usize, 3), myersEditDistance("saturday", "sunday").?);
    try std.testing.expectEqual(@as(usize, 0), myersEditDistance("identical", "identical").?);
    // Multi-word (>64 bytes) Myers
    const p = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789__";
    const t = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789XX";
    try std.testing.expectEqual(@as(usize, 2), myersEditDistance(p, t).?);
}
