//! Tree reductions, prefix scans, relational group-by aggregation, and fused materialization.
//!
//! Strictly Py_LIMITED_API 0x030B0000 compatible. All operations validate exact `list`/`tuple`
//! and exact `int` (`PyLong_CheckExact`, rejecting `bool`, `float`, subclasses, and >i64),
//! perform checked arithmetic, preserve exact Python object identity (`is`), first/last tie
//! selection, insertion order, and slice semantics, and return `GUARD_FALLBACK` before any
//! visible side effect on unsupported inputs or overflow.

const std = @import("std");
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

inline fn extractI64(obj: Object) ?i64 {
    if (k.za_is_long_exact(obj) == 0) return null;
    var ov: c_int = 0;
    const v = py.PyLong_AsLongLongAndOverflow(obj, &ov);
    if (ov != 0 or (v == -1 and py.PyErr_Occurred() != null)) {
        if (py.PyErr_Occurred() != null) py.PyErr_Clear();
        return null;
    }
    return @intCast(v);
}

fn unboxI64Seq(seq: Object, is_list: bool, n: usize, dst: []i64) bool {
    for (0..n) |i| {
        const v = extractI64(seqItem(seq, is_list, i)) orelse return false;
        dst[i] = v;
    }
    return true;
}

fn boxI64List(vals: []const i64) Object {
    const out = py.PyList_New(@intCast(vals.len));
    if (out == null) return null;
    for (vals, 0..) |v, i| {
        const obj = py.PyLong_FromLongLong(@intCast(v));
        if (obj == null) {
            py.Py_DecRef(out);
            return null;
        }
        k.za_list_set_steal(out, @intCast(i), obj);
    }
    return out;
}

fn boxRefIndices(seq: Object, is_list: bool, indices: []const u32) Object {
    const out = py.PyList_New(@intCast(indices.len));
    if (out == null) return null;
    for (indices, 0..) |src_idx, i| {
        const item = seqItem(seq, is_list, src_idx);
        k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(item));
    }
    return out;
}

// =========================================================================
// 1. Prefix Scans (sum; reference-preserving first/last tie max/min)
// =========================================================================
// op:
//   0 = prefix_sum (new boxed sums)
//   1 = prefix_max strict `>`  (first tie wins, preserves exact original PyObject*)
//   2 = prefix_min strict `<`  (first tie wins, preserves exact original PyObject*)
//   3 = prefix_max non-strict `>=` (last tie wins, preserves exact original PyObject*)
//   4 = prefix_min non-strict `<=` (last tie wins, preserves exact original PyObject*)
pub export fn za_prefix_scan_i64(module: Object, seq_obj: Object, op: c_int) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    if (n == 0) return if (op == 0) py.PyList_New(0) else k.za_return_fallback(module);
    if (n > (1 << 22)) return k.za_return_fallback(module);

    var stack_buf: [512]i64 = undefined;
    const use_stack = n <= stack_buf.len;
    const buf = if (use_stack) stack_buf[0..n] else (alloc.alloc(i64, n) catch return k.za_return_fallback(module));
    defer if (!use_stack) alloc.free(buf);

    if (!unboxI64Seq(seq_obj, info.is_list, n, buf)) return k.za_return_fallback(module);

    if (op == 0) {
        var acc: i64 = 0;
        for (buf) |*v| {
            const ov = @addWithOverflow(acc, v.*);
            if (ov[1] != 0) return k.za_return_fallback(module);
            acc = ov[0];
            v.* = acc;
        }
        return boxI64List(buf);
    }

    if (op >= 1 and op <= 4) {
        // All elements have already been validated as exact i64; emit exact borrowed refs + INCREF
        // with zero PyLong_FromLongLong heap allocation!
        const out = py.PyList_New(@intCast(n));
        if (out == null) return null;
        var best_val: i64 = buf[0];
        var best_obj: Object = seqItem(seq_obj, info.is_list, 0);
        k.za_list_set_steal(out, 0, k.za_inc_ref(best_obj));
        switch (op) {
            1 => {
                for (1..n) |i| {
                    const v = buf[i];
                    if (v > best_val) {
                        best_val = v;
                        best_obj = seqItem(seq_obj, info.is_list, i);
                    }
                    k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(best_obj));
                }
            },
            2 => {
                for (1..n) |i| {
                    const v = buf[i];
                    if (v < best_val) {
                        best_val = v;
                        best_obj = seqItem(seq_obj, info.is_list, i);
                    }
                    k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(best_obj));
                }
            },
            3 => {
                for (1..n) |i| {
                    const v = buf[i];
                    if (v >= best_val) {
                        best_val = v;
                        best_obj = seqItem(seq_obj, info.is_list, i);
                    }
                    k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(best_obj));
                }
            },
            4 => {
                for (1..n) |i| {
                    const v = buf[i];
                    if (v <= best_val) {
                        best_val = v;
                        best_obj = seqItem(seq_obj, info.is_list, i);
                    }
                    k.za_list_set_steal(out, @intCast(i), k.za_inc_ref(best_obj));
                }
            },
            else => unreachable,
        }
        return out;
    }

    return k.za_return_fallback(module);
}

// =========================================================================
// 2. Tree Reductions: O(n + m) Prefix Range-Sum & O(n + m log n) Index-Preserving SegTree RMQ
// =========================================================================
// op: 0 = range_sum, 1 = range_min (first tie, preserves PyObject*), 2 = range_max (first tie, preserves PyObject*)
inline fn normalizeSliceBound(raw: i64, n_i64: i64) usize {
    var idx = raw;
    if (idx < 0) idx += n_i64;
    if (idx < 0) return 0;
    if (idx > n_i64) return @intCast(n_i64);
    return @intCast(idx);
}

const SegNode = struct {
    val: i64,
    idx: u32,
};

inline fn mergeMin(a: SegNode, b: SegNode) SegNode {
    if (a.val < b.val) return a;
    if (b.val < a.val) return b;
    return if (a.idx <= b.idx) a else b;
}

inline fn mergeMax(a: SegNode, b: SegNode) SegNode {
    if (a.val > b.val) return a;
    if (b.val > a.val) return b;
    return if (a.idx <= b.idx) a else b;
}

pub export fn za_range_queries_i64(module: Object, xs_obj: Object, queries_obj: Object, op: c_int) Object {
    const xinfo = seqLenAndKind(xs_obj) orelse return k.za_return_fallback(module);
    const qinfo = seqLenAndKind(queries_obj) orelse return k.za_return_fallback(module);
    const n = xinfo.len;
    const m = qinfo.len;
    if (n == 0 or m == 0 or n > 524288 or m > 524288) return k.za_return_fallback(module);

    const xs = alloc.alloc(i64, n) catch return k.za_return_fallback(module);
    defer alloc.free(xs);
    if (!unboxI64Seq(xs_obj, xinfo.is_list, n, xs)) return k.za_return_fallback(module);

    const qlos = alloc.alloc(usize, m) catch return k.za_return_fallback(module);
    defer alloc.free(qlos);
    const qhis = alloc.alloc(usize, m) catch return k.za_return_fallback(module);
    defer alloc.free(qhis);

    const n_i64: i64 = @intCast(n);
    for (0..m) |i| {
        const pair = seqItem(queries_obj, qinfo.is_list, i);
        const pinfo = seqLenAndKind(pair) orelse return k.za_return_fallback(module);
        if (pinfo.len != 2) return k.za_return_fallback(module);
        const lo_raw = extractI64(seqItem(pair, pinfo.is_list, 0)) orelse return k.za_return_fallback(module);
        const hi_raw = extractI64(seqItem(pair, pinfo.is_list, 1)) orelse return k.za_return_fallback(module);
        const lo = normalizeSliceBound(lo_raw, n_i64);
        const hi = normalizeSliceBound(hi_raw, n_i64);
        if (op != 0 and lo >= hi) {
            // min/max on empty slice raises ValueError in Python -> fallback!
            return k.za_return_fallback(module);
        }
        qlos[i] = lo;
        qhis[i] = hi;
    }

    if (op == 0) {
        const res = alloc.alloc(i64, m) catch return k.za_return_fallback(module);
        defer alloc.free(res);
        // O(n) prefix sum in i128, O(1) per query!
        const pref = alloc.alloc(i128, n + 1) catch return k.za_return_fallback(module);
        defer alloc.free(pref);
        pref[0] = 0;
        for (xs, 0..) |v, i| pref[i + 1] = pref[i] + v;
        for (0..m) |i| {
            const lo = qlos[i];
            const hi = qhis[i];
            const s: i128 = if (lo >= hi) 0 else pref[hi] - pref[lo];
            if (s < std.math.minInt(i64) or s > std.math.maxInt(i64)) {
                return k.za_return_fallback(module);
            }
            res[i] = @intCast(s);
        }
        return boxI64List(res);
    }

    if (op == 1 or op == 2) {
        // Iterative bottom-up segment tree of size 2*n storing (val, idx):
        // O(n) build, O(log n) per query, exact first-occurrence tie-breaking,
        // and zero-allocation exact PyObject* reference preservation!
        const tree = alloc.alloc(SegNode, 2 * n) catch return k.za_return_fallback(module);
        defer alloc.free(tree);
        for (xs, 0..) |v, i| {
            tree[n + i] = .{ .val = v, .idx = @intCast(i) };
        }
        var idx: usize = n;
        while (idx > 1) {
            idx -= 1;
            const l = tree[idx << 1];
            const r = tree[(idx << 1) | 1];
            tree[idx] = if (op == 1) mergeMin(l, r) else mergeMax(l, r);
        }

        const win_idx = alloc.alloc(u32, m) catch return k.za_return_fallback(module);
        defer alloc.free(win_idx);

        for (0..m) |i| {
            var l = qlos[i] + n;
            var r = qhis[i] + n;
            var acc: SegNode = .{
                .val = if (op == 1) std.math.maxInt(i64) else std.math.minInt(i64),
                .idx = std.math.maxInt(u32),
            };
            while (l < r) {
                if ((l & 1) != 0) {
                    acc = if (op == 1) mergeMin(acc, tree[l]) else mergeMax(acc, tree[l]);
                    l += 1;
                }
                if ((r & 1) != 0) {
                    r -= 1;
                    acc = if (op == 1) mergeMin(acc, tree[r]) else mergeMax(acc, tree[r]);
                }
                l >>= 1;
                r >>= 1;
            }
            win_idx[i] = acc.idx;
        }
        return boxRefIndices(xs_obj, xinfo.is_list, win_idx);
    }

    return k.za_return_fallback(module);
}

// Associative scalar monoid reduction: op 0 = product, op 1 = xor
pub export fn za_monoid_reduce_i64(module: Object, seq_obj: Object, op: c_int) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    if (op == 0) {
        var acc: i64 = 1;
        for (0..n) |i| {
            const v = extractI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
            const ov = @mulWithOverflow(acc, v);
            if (ov[1] != 0) return k.za_return_fallback(module);
            acc = ov[0];
        }
        return py.PyLong_FromLongLong(@intCast(acc));
    } else if (op == 1) {
        var acc: i64 = 0;
        for (0..n) |i| {
            const v = extractI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
            acc ^= v;
        }
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return k.za_return_fallback(module);
}

// =========================================================================
// 3. Relational Group-By Hash Aggregation (Exact Insertion Order + Key/Singleton Ref Preservation)
// =========================================================================

inline fn hashI64(x: i64) usize {
    var z: u64 = @bitCast(x);
    z = (z ^ (z >> 30)) *% 0xbf58476d1ce4e5b9;
    z = (z ^ (z >> 27)) *% 0x94d049bb133111eb;
    z = z ^ (z >> 31);
    return @intCast(z);
}

const GroupSlot = struct {
    key: i64 = 0,
    val: i64 = 0,
    key_obj: Object = null,       // Borrowed exact first key PyObject*
    first_val_obj: Object = null, // Borrowed exact first value PyObject* (for singleton if/else form)
    count: u32 = 0,
    occupied: bool = false,
};

// op:
//   0 = group_by_sum (`out[k] = out.get(k, 0) + v`): preserves exact first key_obj; sums boxed
//   1 = group_by_count (sequence of k): preserves exact first key_obj
//   2 = group_by_sum (`if k in out: out[k] += v; else: out[k] = v`): preserves exact first key_obj AND exact singleton value PyObject* when count == 1!
pub export fn za_groupby_i64(module: Object, seq_obj: Object, op: c_int) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    if (n == 0) return py.PyDict_New();
    if (n > 524288) return k.za_return_fallback(module);

    // Open-addressed table sized >= 2 * n (power of two)
    var cap: usize = 16;
    while (cap < n * 2) cap <<= 1;
    const mask = cap - 1;

    const slots = alloc.alloc(GroupSlot, cap) catch return k.za_return_fallback(module);
    defer alloc.free(slots);
    @memset(slots, .{});

    const order = alloc.alloc(u32, n) catch return k.za_return_fallback(module);
    defer alloc.free(order);
    var unique_cnt: usize = 0;

    if (op == 0 or op == 2) {
        for (0..n) |i| {
            const pair = seqItem(seq_obj, info.is_list, i);
            const pinfo = seqLenAndKind(pair) orelse return k.za_return_fallback(module);
            if (pinfo.len != 2) return k.za_return_fallback(module);
            const kobj = seqItem(pair, pinfo.is_list, 0);
            const vobj = seqItem(pair, pinfo.is_list, 1);
            const key = extractI64(kobj) orelse return k.za_return_fallback(module);
            const val = extractI64(vobj) orelse return k.za_return_fallback(module);

            var idx = hashI64(key) & mask;
            while (true) {
                if (!slots[idx].occupied) {
                    slots[idx] = .{
                        .key = key,
                        .val = val,
                        .key_obj = kobj,
                        .first_val_obj = vobj,
                        .count = 1,
                        .occupied = true,
                    };
                    order[unique_cnt] = @intCast(idx);
                    unique_cnt += 1;
                    break;
                }
                if (slots[idx].key == key) {
                    const ov = @addWithOverflow(slots[idx].val, val);
                    if (ov[1] != 0) return k.za_return_fallback(module);
                    slots[idx].val = ov[0];
                    slots[idx].count +|= 1;
                    break;
                }
                idx = (idx + 1) & mask;
            }
        }
    } else if (op == 1) {
        for (0..n) |i| {
            const kobj = seqItem(seq_obj, info.is_list, i);
            const key = extractI64(kobj) orelse return k.za_return_fallback(module);
            var idx = hashI64(key) & mask;
            while (true) {
                if (!slots[idx].occupied) {
                    slots[idx] = .{
                        .key = key,
                        .val = 1,
                        .key_obj = kobj,
                        .first_val_obj = null,
                        .count = 1,
                        .occupied = true,
                    };
                    order[unique_cnt] = @intCast(idx);
                    unique_cnt += 1;
                    break;
                }
                if (slots[idx].key == key) {
                    slots[idx].val += 1;
                    slots[idx].count +|= 1;
                    break;
                }
                idx = (idx + 1) & mask;
            }
        }
    } else {
        return k.za_return_fallback(module);
    }

    const dict = py.PyDict_New();
    if (dict == null) return null;
    for (order[0..unique_cnt]) |slot_idx| {
        const s = slots[slot_idx];
        const vobj: Object = if (op == 2 and s.count == 1)
            k.za_inc_ref(s.first_val_obj)
        else
            py.PyLong_FromLongLong(@intCast(s.val));
        if (vobj == null) {
            py.Py_DecRef(dict);
            return null;
        }
        // PyDict_SetItem increfs both key_obj and vobj; key_obj is borrowed from seq_obj so
        // we preserve exact Python first-key identity without allocating a new PyLong!
        const rc = py.PyDict_SetItem(dict, s.key_obj, vobj);
        py.Py_DecRef(vobj);
        if (rc < 0) {
            py.Py_DecRef(dict);
            return null;
        }
    }
    return dict;
}

// =========================================================================
// 4. Fused Materialization (Identity Filter [ref-preserving], Filter+Affine Map, Zip-Affine)
// =========================================================================
// cmp_op low byte: 0=none(all), 1=gt, 2=ge, 3=lt, 4=le, 5=eq, 6=ne
// cmp_op & 0x100:  preserve exact original PyObject* references (ONLY for identity filter `[x for x in xs if ...]`)
pub export fn za_fused_filter_map_i64(
    module: Object,
    seq_obj: Object,
    scale: i64,
    bias: i64,
    cmp_op_raw: c_int,
    thresh: i64,
) Object {
    const info = seqLenAndKind(seq_obj) orelse return k.za_return_fallback(module);
    const n = info.len;
    if (n == 0) return py.PyList_New(0);
    if (n > (1 << 22)) return k.za_return_fallback(module);

    const preserve_refs = (cmp_op_raw & 0x100) != 0;
    const cmp_op = cmp_op_raw & 0xFF;

    if (preserve_refs) {
        var stack_idx: [512]u32 = undefined;
        const use_stack = n <= stack_idx.len;
        const idx_buf = if (use_stack) stack_idx[0..n] else (alloc.alloc(u32, n) catch return k.za_return_fallback(module));
        defer if (!use_stack) alloc.free(idx_buf);

        var out_cnt: usize = 0;
        for (0..n) |i| {
            const x = extractI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
            const keep = switch (cmp_op) {
                0 => true,
                1 => x > thresh,
                2 => x >= thresh,
                3 => x < thresh,
                4 => x <= thresh,
                5 => x == thresh,
                6 => x != thresh,
                else => return k.za_return_fallback(module),
            };
            if (keep) {
                idx_buf[out_cnt] = @intCast(i);
                out_cnt += 1;
            }
        }
        return boxRefIndices(seq_obj, info.is_list, idx_buf[0..out_cnt]);
    }

    var stack_buf: [512]i64 = undefined;
    const use_stack = n <= stack_buf.len;
    const out_buf = if (use_stack) stack_buf[0..n] else (alloc.alloc(i64, n) catch return k.za_return_fallback(module));
    defer if (!use_stack) alloc.free(out_buf);

    var out_cnt: usize = 0;
    for (0..n) |i| {
        const x = extractI64(seqItem(seq_obj, info.is_list, i)) orelse return k.za_return_fallback(module);
        const keep = switch (cmp_op) {
            0 => true,
            1 => x > thresh,
            2 => x >= thresh,
            3 => x < thresh,
            4 => x <= thresh,
            5 => x == thresh,
            6 => x != thresh,
            else => return k.za_return_fallback(module),
        };
        if (keep) {
            const p = @mulWithOverflow(x, scale);
            if (p[1] != 0) return k.za_return_fallback(module);
            const s = @addWithOverflow(p[0], bias);
            if (s[1] != 0) return k.za_return_fallback(module);
            out_buf[out_cnt] = s[0];
            out_cnt += 1;
        }
    }

    return boxI64List(out_buf[0..out_cnt]);
}

pub export fn za_fused_zip_affine_i64(
    module: Object,
    xs_obj: Object,
    ys_obj: Object,
    a: i64,
    b: i64,
    bias: i64,
) Object {
    const xinfo = seqLenAndKind(xs_obj) orelse return k.za_return_fallback(module);
    const yinfo = seqLenAndKind(ys_obj) orelse return k.za_return_fallback(module);
    const n = @min(xinfo.len, yinfo.len);
    if (n == 0) return py.PyList_New(0);
    if (n > (1 << 22)) return k.za_return_fallback(module);

    var stack_buf: [512]i64 = undefined;
    const use_stack = n <= stack_buf.len;
    const out_buf = if (use_stack) stack_buf[0..n] else (alloc.alloc(i64, n) catch return k.za_return_fallback(module));
    defer if (!use_stack) alloc.free(out_buf);

    for (0..n) |i| {
        const x = extractI64(seqItem(xs_obj, xinfo.is_list, i)) orelse return k.za_return_fallback(module);
        const y = extractI64(seqItem(ys_obj, yinfo.is_list, i)) orelse return k.za_return_fallback(module);
        const p1 = @mulWithOverflow(a, x);
        if (p1[1] != 0) return k.za_return_fallback(module);
        const p2 = @mulWithOverflow(b, y);
        if (p2[1] != 0) return k.za_return_fallback(module);
        const s1 = @addWithOverflow(p1[0], p2[0]);
        if (s1[1] != 0) return k.za_return_fallback(module);
        const s2 = @addWithOverflow(s1[0], bias);
        if (s2[1] != 0) return k.za_return_fallback(module);
        out_buf[i] = s2[0];
    }

    return boxI64List(out_buf[0..n]);
}
