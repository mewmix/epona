const std = @import("std");
const simd = @import("core_simd.zig");
const k = @import("kernels.zig");

const py = k.py;
const Object = k.Object;

// ============================================================================
// Tier 2: Recursive Runtime Schema Descriptor Engine
// ============================================================================

pub const NodeKind = enum(u8) {
    any = 0,
    int_ = 1,
    float_ = 2,
    bool_ = 3,
    str_ = 4,
    bytes_ = 5,
    none_ = 6,
    list_ = 7,
    tuple_ = 8,
    dict_ = 9,
    struct_ = 10,
    optional_ = 11,
    union_ = 12,
};

pub const STR_FLAG_ASCII: u32 = 1 << 0;
pub const STR_FLAG_HEX: u32 = 1 << 1;
pub const STR_FLAG_EMIT_VERIFIED: u32 = 1 << 2;

pub const INT_FLAG_HAS_MIN: u32 = 1 << 0;
pub const INT_FLAG_HAS_MAX: u32 = 1 << 1;

pub const FLOAT_FLAG_HAS_MIN: u32 = 1 << 0;
pub const FLOAT_FLAG_HAS_MAX: u32 = 1 << 1;
pub const FLOAT_FLAG_FINITE: u32 = 1 << 2;

pub const EXTRA_IGNORE: u32 = 0;
pub const EXTRA_FORBID: u32 = 1;
pub const EXTRA_ALLOW: u32 = 2;

pub const SchemaNode = extern struct {
    kind: u8,
    _pad0: u8 = 0,
    _pad1: u16 = 0,
    flags: u32 = 0,
    min_i: i64 = 0,
    max_i: i64 = 0,
    min_f: f64 = 0.0,
    max_f: f64 = 0.0,
    child_start: u32 = 0, // child index or start index in children/fields array
    child_count: u32 = 0, // count for tuple/union/struct, or key/val node for dict
};

pub const StructField = extern struct {
    name: Object, // interned Python str (borrowed from SchemaObject)
    node_idx: u32,
    required: u8,
    _pad0: u8 = 0,
    _pad1: u16 = 0,
    default_val: Object, // NULL if no default
};

const MAX_SCHEMA_DEPTH: u32 = 32;

const SchemaArena = struct {
    module: Object,
    nodes: []const SchemaNode,
    children: []const u32,
    fields: []const StructField,
};

fn validateNode(arena: *const SchemaArena, node_idx: u32, obj: Object, depth: u32) Object {
    if (depth >= MAX_SCHEMA_DEPTH or node_idx >= arena.nodes.len) {
        return k.za_return_fallback(arena.module);
    }
    const node = &arena.nodes[node_idx];
    const kind: NodeKind = @enumFromInt(node.kind);
    switch (kind) {
        .any => return k.za_inc_ref(obj),
        .none_ => {
            if (obj == k.za_borrowed_none()) return k.za_return_none();
            return k.za_return_fallback(arena.module);
        },
        .bool_ => {
            if (k.za_is_bool(obj) != 0) return k.za_inc_ref(obj);
            return k.za_return_fallback(arena.module);
        },
        .int_ => {
            // Strict int (reject bool, which is a subclass of int in Python)
            if (k.za_is_long_exact(obj) == 0) return k.za_return_fallback(arena.module);
            if ((node.flags & (INT_FLAG_HAS_MIN | INT_FLAG_HAS_MAX)) == 0) {
                // Arbitrary precision int with no bounds passes immediately!
                return k.za_inc_ref(obj);
            }
            const v = k.extractExactI64(obj) orelse return k.za_return_fallback(arena.module);
            if ((node.flags & INT_FLAG_HAS_MIN) != 0 and v < node.min_i) return k.za_return_fallback(arena.module);
            if ((node.flags & INT_FLAG_HAS_MAX) != 0 and v > node.max_i) return k.za_return_fallback(arena.module);
            return k.za_inc_ref(obj);
        },
        .float_ => {
            const v = k.extractNumberF64(obj) orelse return k.za_return_fallback(arena.module);
            if ((node.flags & FLOAT_FLAG_FINITE) != 0 and !std.math.isFinite(v)) {
                return k.za_return_fallback(arena.module);
            }
            if ((node.flags & FLOAT_FLAG_HAS_MIN) != 0 and v < node.min_f) return k.za_return_fallback(arena.module);
            if ((node.flags & FLOAT_FLAG_HAS_MAX) != 0 and v > node.max_f) return k.za_return_fallback(arena.module);
            if (k.za_is_float_exact(obj) != 0) {
                return k.za_inc_ref(obj);
            }
            // Coerce int -> float matching Pydantic/Python semantics
            return py.PyFloat_FromDouble(v);
        },
        .str_ => {
            const is_verified = k.za_is_verified_str(arena.module, obj) != 0;
            if (!is_verified and k.za_is_unicode_exact(obj) == 0) {
                return k.za_return_fallback(arena.module);
            }
            const needs_bounds = (node.min_i > 0 or node.max_i >= 0);
            const needs_ascii = (node.flags & STR_FLAG_ASCII) != 0;
            const needs_hex = (node.flags & STR_FLAG_HEX) != 0;
            const emit_verified = (node.flags & STR_FLAG_EMIT_VERIFIED) != 0;

            if (needs_bounds and !needs_ascii and !needs_hex and !emit_verified) {
                const length = py.PyUnicode_GetLength(obj);
                if (length < node.min_i or (node.max_i >= 0 and length > node.max_i))
                    return k.za_return_fallback(arena.module);
                return k.za_inc_ref(obj);
            }
            if (!needs_bounds and !needs_ascii and !needs_hex) {
                if (emit_verified and !is_verified) {
                    var sz: py.Py_ssize_t = 0;
                    const ptr = py.PyUnicode_AsUTF8AndSize(obj, &sz);
                    if (ptr == null) return null;
                    return k.za_new_verified_str(arena.module, ptr, sz);
                }
                return k.za_inc_ref(obj);
            }
            var sz: py.Py_ssize_t = 0;
            const ptr = py.PyUnicode_AsUTF8AndSize(obj, &sz);
            if (ptr == null) return null;
            const slice = ptr[0..@intCast(sz)];

            // Check ASCII first (if ASCII, UTF-8 byte len == Unicode char len!)
            if (needs_ascii) {
                if (!is_verified and !simd.isAscii(slice)) return k.za_return_fallback(arena.module);
            }
            if (needs_bounds) {
                const char_len: i64 = if (needs_ascii or simd.isAscii(slice))
                    @intCast(slice.len)
                else
                    @intCast(py.PyUnicode_GetLength(obj));
                if (node.min_i > 0 and char_len < node.min_i) return k.za_return_fallback(arena.module);
                if (node.max_i >= 0 and char_len > node.max_i) return k.za_return_fallback(arena.module);
            }
            if (needs_hex) {
                const body = simd.strip0x(slice);
                if ((body.len & 1) != 0) return k.za_return_fallback(arena.module);
                for (body) |ch| {
                    if (simd.nibble(ch) == null) return k.za_return_fallback(arena.module);
                }
            }
            if (emit_verified and !is_verified) {
                return k.za_new_verified_str(arena.module, ptr, sz);
            }
            return k.za_inc_ref(obj);
        },
        .bytes_ => {
            if (k.za_is_bytes_exact(obj) == 0) return k.za_return_fallback(arena.module);
            const sz: i64 = @intCast(py.PyBytes_Size(obj));
            if (node.min_i > 0 and sz < node.min_i) return k.za_return_fallback(arena.module);
            if (node.max_i >= 0 and sz > node.max_i) return k.za_return_fallback(arena.module);
            return k.za_inc_ref(obj);
        },
        .optional_ => {
            if (obj == k.za_borrowed_none()) return k.za_return_none();
            return validateNode(arena, node.child_start, obj, depth + 1);
        },
        .union_ => {
            const fb = k.za_borrowed_fallback(arena.module);
            const c_slice = arena.children[node.child_start .. node.child_start + node.child_count];
            for (c_slice) |cidx| {
                const res = validateNode(arena, cidx, obj, depth + 1);
                if (res == null) return null;
                if (res != fb) return res;
                py.Py_DecRef(res);
            }
            return k.za_return_fallback(arena.module);
        },
        .list_ => {
            if (k.za_is_list_exact(obj) == 0) return k.za_return_fallback(arena.module);
            const n: usize = @intCast(py.PyList_Size(obj));
            if (node.min_i > 0 and @as(i64, @intCast(n)) < node.min_i) return k.za_return_fallback(arena.module);
            if (node.max_i >= 0 and @as(i64, @intCast(n)) > node.max_i) return k.za_return_fallback(arena.module);

            const out = py.PyList_New(@intCast(n));
            if (out == null) return null;
            const fb = k.za_borrowed_fallback(arena.module);
            const child_idx = node.child_start;
            for (0..n) |i| {
                const elem = k.za_list_get_borrowed(obj, @intCast(i));
                const v = validateNode(arena, child_idx, elem, depth + 1);
                if (v == null or v == fb) {
                    py.Py_DecRef(out);
                    return v;
                }
                k.za_list_set_steal(out, @intCast(i), v);
            }
            return out;
        },
        .tuple_ => {
            const is_tup = k.za_is_tuple_exact(obj) != 0;
            const is_lst = !is_tup and (k.za_is_list_exact(obj) != 0);
            if (!is_tup and !is_lst) return k.za_return_fallback(arena.module);
            const n: usize = @intCast(if (is_tup) py.PyTuple_Size(obj) else py.PyList_Size(obj));
            if (n != node.child_count) return k.za_return_fallback(arena.module);

            const out = py.PyTuple_New(@intCast(n));
            if (out == null) return null;
            const fb = k.za_borrowed_fallback(arena.module);
            const c_slice = arena.children[node.child_start .. node.child_start + node.child_count];
            for (c_slice, 0..) |cidx, i| {
                const elem = if (is_tup) k.za_tuple_get_borrowed(obj, @intCast(i)) else k.za_list_get_borrowed(obj, @intCast(i));
                const v = validateNode(arena, cidx, elem, depth + 1);
                if (v == null or v == fb) {
                    py.Py_DecRef(out);
                    return v;
                }
                k.za_tuple_set_steal(out, @intCast(i), v);
            }
            return out;
        },
        .dict_ => {
            if (k.za_is_dict_exact(obj) == 0) return k.za_return_fallback(arena.module);
            const out = py.PyDict_New();
            if (out == null) return null;
            const fb = k.za_borrowed_fallback(arena.module);
            const key_node = node.child_start;
            const val_node = node.child_count;
            var pos: py.Py_ssize_t = 0;
            var key_obj: Object = null;
            var val_obj: Object = null;
            while (py.PyDict_Next(obj, &pos, &key_obj, &val_obj) != 0) {
                const vk = validateNode(arena, key_node, key_obj, depth + 1);
                if (vk == null or vk == fb) {
                    py.Py_DecRef(out);
                    return vk;
                }
                const vv = validateNode(arena, val_node, val_obj, depth + 1);
                if (vv == null or vv == fb) {
                    py.Py_DecRef(vk);
                    py.Py_DecRef(out);
                    return vv;
                }
                const rc = py.PyDict_SetItem(out, vk, vv);
                py.Py_DecRef(vk);
                py.Py_DecRef(vv);
                if (rc < 0) {
                    py.Py_DecRef(out);
                    return null;
                }
            }
            return out;
        },
        .struct_ => {
            if (k.za_is_dict_exact(obj) == 0) return k.za_return_fallback(arena.module);
            const f_slice = arena.fields[node.child_start .. node.child_start + node.child_count];
            const out = py.PyDict_New();
            if (out == null) return null;
            const fb = k.za_borrowed_fallback(arena.module);
            var matched: usize = 0;

            for (f_slice) |fld| {
                const raw = k.za_dict_get_borrowed(obj, fld.name);
                if (raw == null) {
                    if (fld.required != 0) {
                        py.Py_DecRef(out);
                        return k.za_return_fallback(arena.module);
                    }
                    if (fld.default_val != null) {
                        const rc = py.PyDict_SetItem(out, fld.name, fld.default_val);
                        if (rc < 0) {
                            py.Py_DecRef(out);
                            return null;
                        }
                    }
                    continue;
                }
                matched += 1;
                const val = validateNode(arena, fld.node_idx, raw, depth + 1);
                if (val == null or val == fb) {
                    py.Py_DecRef(out);
                    return val;
                }
                const rc = py.PyDict_SetItem(out, fld.name, val);
                py.Py_DecRef(val);
                if (rc < 0) {
                    py.Py_DecRef(out);
                    return null;
                }
            }
            const input_len: usize = @intCast(py.PyDict_Size(obj));
            if (input_len > matched) {
                if (node.flags == EXTRA_FORBID) {
                    py.Py_DecRef(out);
                    return k.za_return_fallback(arena.module);
                } else if (node.flags == EXTRA_ALLOW) {
                    var pos: py.Py_ssize_t = 0;
                    var key_obj: Object = null;
                    var val_obj: Object = null;
                    while (py.PyDict_Next(obj, &pos, &key_obj, &val_obj) != 0) {
                        if (py.PyDict_Contains(out, key_obj) == 0) {
                            if (py.PyDict_SetItem(out, key_obj, val_obj) < 0) {
                                py.Py_DecRef(out);
                                return null;
                            }
                        }
                    }
                }
            }
            return out;
        },
    }
}

fn checkNode(arena: *const SchemaArena, node_idx: u32, obj: Object, depth: u32) bool {
    if (depth >= MAX_SCHEMA_DEPTH or node_idx >= arena.nodes.len) return false;
    const node = &arena.nodes[node_idx];
    const kind: NodeKind = @enumFromInt(node.kind);
    switch (kind) {
        .any => return true,
        .none_ => return obj == k.za_borrowed_none(),
        .bool_ => return k.za_is_bool(obj) != 0,
        .int_ => {
            if (k.za_is_long_exact(obj) == 0) return false;
            if ((node.flags & (INT_FLAG_HAS_MIN | INT_FLAG_HAS_MAX)) == 0) return true;
            const v = k.extractExactI64(obj) orelse return false;
            if ((node.flags & INT_FLAG_HAS_MIN) != 0 and v < node.min_i) return false;
            if ((node.flags & INT_FLAG_HAS_MAX) != 0 and v > node.max_i) return false;
            return true;
        },
        .float_ => {
            // Float conversion of larger ints can round onto a schema bound.
            if ((node.flags & (FLOAT_FLAG_HAS_MIN | FLOAT_FLAG_HAS_MAX)) != 0 and k.za_is_long_exact(obj) != 0) {
                const iv = k.extractExactI64(obj) orelse return false;
                if (iv < -(1 << 53) or iv > (1 << 53)) return false;
            }
            const v = k.extractNumberF64(obj) orelse return false;
            if ((node.flags & FLOAT_FLAG_FINITE) != 0 and !std.math.isFinite(v)) return false;
            if ((node.flags & FLOAT_FLAG_HAS_MIN) != 0 and v < node.min_f) return false;
            if ((node.flags & FLOAT_FLAG_HAS_MAX) != 0 and v > node.max_f) return false;
            return true;
        },
        .str_ => {
            const is_verified = k.za_is_verified_str(arena.module, obj) != 0;
            if (!is_verified and k.za_is_unicode_exact(obj) == 0) return false;
            const needs_bounds = (node.min_i > 0 or node.max_i >= 0);
            const needs_ascii = (node.flags & STR_FLAG_ASCII) != 0;
            const needs_hex = (node.flags & STR_FLAG_HEX) != 0;
            if (!needs_ascii and !needs_hex) {
                if (!needs_bounds) return true;
                const length = py.PyUnicode_GetLength(obj);
                return length >= node.min_i and (node.max_i < 0 or length <= node.max_i);
            }
            var sz: py.Py_ssize_t = 0;
            const ptr = py.PyUnicode_AsUTF8AndSize(obj, &sz);
            if (ptr == null) {
                py.PyErr_Clear();
                return false;
            }
            const slice = ptr[0..@intCast(sz)];
            if (needs_ascii and !is_verified and !simd.isAscii(slice)) return false;
            if (needs_bounds) {
                const char_len: i64 = if (needs_ascii or simd.isAscii(slice))
                    @intCast(slice.len)
                else
                    @intCast(py.PyUnicode_GetLength(obj));
                if (node.min_i > 0 and char_len < node.min_i) return false;
                if (node.max_i >= 0 and char_len > node.max_i) return false;
            }
            if (needs_hex) {
                const body = simd.strip0x(slice);
                if ((body.len & 1) != 0) return false;
                for (body) |ch| {
                    if (simd.nibble(ch) == null) return false;
                }
            }
            return true;
        },
        .bytes_ => {
            if (k.za_is_bytes_exact(obj) == 0) return false;
            const sz: i64 = @intCast(py.PyBytes_Size(obj));
            if (node.min_i > 0 and sz < node.min_i) return false;
            if (node.max_i >= 0 and sz > node.max_i) return false;
            return true;
        },
        .optional_ => {
            if (obj == k.za_borrowed_none()) return true;
            return checkNode(arena, node.child_start, obj, depth + 1);
        },
        .union_ => {
            const c_slice = arena.children[node.child_start .. node.child_start + node.child_count];
            for (c_slice) |cidx| {
                if (checkNode(arena, cidx, obj, depth + 1)) return true;
            }
            return false;
        },
        .list_ => {
            if (k.za_is_list_exact(obj) == 0) return false;
            const n: usize = @intCast(py.PyList_Size(obj));
            if (node.min_i > 0 and @as(i64, @intCast(n)) < node.min_i) return false;
            if (node.max_i >= 0 and @as(i64, @intCast(n)) > node.max_i) return false;
            const child_idx = node.child_start;
            for (0..n) |i| {
                if (!checkNode(arena, child_idx, k.za_list_get_borrowed(obj, @intCast(i)), depth + 1)) return false;
            }
            return true;
        },
        .tuple_ => {
            const is_tup = k.za_is_tuple_exact(obj) != 0;
            const is_lst = !is_tup and (k.za_is_list_exact(obj) != 0);
            if (!is_tup and !is_lst) return false;
            const n: usize = @intCast(if (is_tup) py.PyTuple_Size(obj) else py.PyList_Size(obj));
            if (n != node.child_count) return false;
            const c_slice = arena.children[node.child_start .. node.child_start + node.child_count];
            for (c_slice, 0..) |cidx, i| {
                const elem = if (is_tup) k.za_tuple_get_borrowed(obj, @intCast(i)) else k.za_list_get_borrowed(obj, @intCast(i));
                if (!checkNode(arena, cidx, elem, depth + 1)) return false;
            }
            return true;
        },
        .dict_ => {
            if (k.za_is_dict_exact(obj) == 0) return false;
            var pos: py.Py_ssize_t = 0;
            var key_obj: Object = null;
            var val_obj: Object = null;
            while (py.PyDict_Next(obj, &pos, &key_obj, &val_obj) != 0) {
                if (!checkNode(arena, node.child_start, key_obj, depth + 1)) return false;
                if (!checkNode(arena, node.child_count, val_obj, depth + 1)) return false;
            }
            return true;
        },
        .struct_ => {
            if (k.za_is_dict_exact(obj) == 0) return false;
            const f_slice = arena.fields[node.child_start .. node.child_start + node.child_count];
            var matched: usize = 0;
            for (f_slice) |fld| {
                const raw = k.za_dict_get_borrowed(obj, fld.name);
                if (raw == null) {
                    if (fld.required != 0) return false;
                    continue;
                }
                matched += 1;
                if (!checkNode(arena, fld.node_idx, raw, depth + 1)) return false;
            }
            if (node.flags == EXTRA_FORBID) {
                const input_len: usize = @intCast(py.PyDict_Size(obj));
                if (input_len > matched) return false;
            }
            return true;
        },
    }
}

export fn za_schema_check(
    module: Object,
    nodes_ptr: [*]const SchemaNode,
    node_count: usize,
    children_ptr: ?[*]const u32,
    children_count: usize,
    fields_ptr: ?[*]const StructField,
    fields_count: usize,
    root_idx: u32,
    obj: Object,
) Object {
    const arena = SchemaArena{
        .module = module,
        .nodes = nodes_ptr[0..node_count],
        .children = if (children_ptr) |p| p[0..children_count] else &.{},
        .fields = if (fields_ptr) |p| p[0..fields_count] else &.{},
    };
    if (checkNode(&arena, root_idx, obj, 0)) {
        return k.za_return_bool(1);
    }
    return k.za_return_fallback(module);
}

export fn za_schema_validate(
    module: Object,
    nodes_ptr: [*]const SchemaNode,
    node_count: usize,
    children_ptr: ?[*]const u32,
    children_count: usize,
    fields_ptr: ?[*]const StructField,
    fields_count: usize,
    root_idx: u32,
    obj: Object,
) Object {
    const arena = SchemaArena{
        .module = module,
        .nodes = nodes_ptr[0..node_count],
        .children = if (children_ptr) |p| p[0..children_count] else &.{},
        .fields = if (fields_ptr) |p| p[0..fields_count] else &.{},
    };
    return validateNode(&arena, root_idx, obj, 0);
}

export fn za_schema_validate_batch(
    module: Object,
    nodes_ptr: [*]const SchemaNode,
    node_count: usize,
    children_ptr: ?[*]const u32,
    children_count: usize,
    fields_ptr: ?[*]const StructField,
    fields_count: usize,
    root_idx: u32,
    list_obj: Object,
) Object {
    if (k.za_is_list_exact(list_obj) == 0) return k.za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    const out = py.PyList_New(@intCast(n));
    if (out == null) return null;
    const arena = SchemaArena{
        .module = module,
        .nodes = nodes_ptr[0..node_count],
        .children = if (children_ptr) |p| p[0..children_count] else &.{},
        .fields = if (fields_ptr) |p| p[0..fields_count] else &.{},
    };
    const fb = k.za_borrowed_fallback(module);
    for (0..n) |i| {
        const item = k.za_list_get_borrowed(list_obj, @intCast(i));
        const res = validateNode(&arena, root_idx, item, 0);
        if (res == null or res == fb) {
            py.Py_DecRef(out);
            return res;
        }
        k.za_list_set_steal(out, @intCast(i), res);
    }
    return out;
}

/// Fused schema-driven filter & numeric sum over list[dict] WITHOUT allocating validated dicts!
export fn za_schema_filter_sum_f64(
    module: Object,
    list_obj: Object,
    filter_key: Object,
    cmp_op: c_int, // 1=>, 2=>=, 3=<, 4=<=, 5===, 6=!=
    threshold: f64,
    sum_key: Object,
) Object {
    if (k.za_is_list_exact(list_obj) == 0) return k.za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    var acc: f64 = 0.0;
    for (0..n) |i| {
        const rec = k.za_list_get_borrowed(list_obj, @intCast(i));
        if (k.za_is_dict_exact(rec) == 0) return k.za_return_fallback(module);
        const fobj = k.za_dict_get_borrowed(rec, filter_key);
        const sobj = k.za_dict_get_borrowed(rec, sum_key);
        if (fobj == null or sobj == null) return k.za_return_fallback(module);
        const fv = k.extractNumberF64(fobj) orelse return k.za_return_fallback(module);
        const keep = switch (cmp_op) {
            0 => true,
            1 => fv > threshold,
            2 => fv >= threshold,
            3 => fv < threshold,
            4 => fv <= threshold,
            5 => fv == threshold,
            6 => fv != threshold,
            else => return k.za_return_fallback(module),
        };
        if (keep) {
            const sv = k.extractNumberF64(sobj) orelse return k.za_return_fallback(module);
            acc += sv;
        }
    }
    return py.PyFloat_FromDouble(acc);
}

// ============================================================================
// Tier 2: Generalized Binary Protocol Descriptor Engine + LazyRecord Support
// ============================================================================

pub const BinKind = enum(u8) {
    u8_ = 0,
    u16_be = 1,
    u16_le = 2,
    u32_be = 3,
    u32_le = 4,
    u64_be = 5,
    u64_le = 6,
    i8_ = 7,
    i16_be = 8,
    i16_le = 9,
    i32_be = 10,
    i32_le = 11,
    i64_be = 12,
    i64_le = 13,
    f32_be = 14,
    f32_le = 15,
    f64_be = 16,
    f64_le = 17,
    bool_u8 = 18,
    fixed_bytes = 19, // param = length
    len_u16_bytes = 20, // big-endian u16 length prefix + bytes
    len_u16_str = 21, // big-endian u16 length prefix + UTF-8 str
    len_u32_bytes = 22, // big-endian u32 length prefix + bytes
    u256_be = 23, // 32-byte big-endian unsigned int (arbitrary precision)
    varint_u64 = 24, // LEB128 unsigned varint
};

pub const BinFieldDesc = extern struct {
    kind: u8,
    _pad0: u8 = 0,
    param: u16 = 0,
};

fn readVarintU64(data: []const u8, pos: *usize) ?u64 {
    var result: u64 = 0;
    var shift: u6 = 0;
    var i: usize = 0;
    while (i < 10) : (i += 1) {
        if (pos.* >= data.len) return null;
        const b = data[pos.*];
        pos.* += 1;
        if (i == 9 and b > 1) return null; // overflow u64
        result |= @as(u64, b & 0x7f) << shift;
        if ((b & 0x80) == 0) return result;
        shift += 7;
    }
    return null;
}

fn pythonU256(module: Object, word: *const [32]u8) Object {
    const number = std.mem.readInt(u256, word, .big);
    if (number <= std.math.maxInt(u64)) return py.PyLong_FromUnsignedLongLong(@intCast(number));
    const limbs = [4]u64{
        @truncate(number >> 192), @truncate(number >> 128),
        @truncate(number >> 64),  @truncate(number),
    };
    const first: usize = if (limbs[0] != 0) 0 else if (limbs[1] != 0) 1 else 2;
    return k.za_long_from_limbs(module, limbs[first..].ptr, limbs.len - first);
}

/// Comptime-specialized integer/float unpacker helper.
inline fn readPrim(comptime T: type, comptime endian: std.builtin.Endian, data: []const u8, pos: *usize) ?T {
    const sz = @sizeOf(T);
    if (pos.* + sz > data.len) return null;
    const p = pos.*;
    pos.* += sz;
    if (T == f32) {
        const bits = std.mem.readInt(u32, data[p..][0..4], endian);
        return @bitCast(bits);
    } else if (T == f64) {
        const bits = std.mem.readInt(u64, data[p..][0..8], endian);
        return @bitCast(bits);
    } else {
        return std.mem.readInt(T, data[p..][0..sz], endian);
    }
}

/// Validate a binary buffer against a BinFieldDesc[] and record each field's byte offset & length.
/// Used by LazyRecord so zero Python objects are created until field access!
pub fn scanBinOffsets(
    fields: []const BinFieldDesc,
    data: []const u8,
    offsets: []u32,
    lengths: []u32,
    exact_len: bool,
) bool {
    if (data.len > std.math.maxInt(u32)) return false;
    var pos: usize = 0;
    for (fields, 0..) |f, idx| {
        const start = pos;
        const kind: BinKind = @enumFromInt(f.kind);
        switch (kind) {
            .u8_, .i8_, .bool_u8 => {
                if (1 > data.len - pos) return false;
                if (kind == .bool_u8 and data[pos] > 1) return false;
                pos += 1;
            },
            .u16_be, .u16_le, .i16_be, .i16_le => {
                if (2 > data.len - pos) return false;
                pos += 2;
            },
            .u32_be, .u32_le, .i32_be, .i32_le, .f32_be, .f32_le => {
                if (4 > data.len - pos) return false;
                pos += 4;
            },
            .u64_be, .u64_le, .i64_be, .i64_le, .f64_be, .f64_le => {
                if (8 > data.len - pos) return false;
                pos += 8;
            },
            .u256_be => {
                if (32 > data.len - pos) return false;
                pos += 32;
            },
            .fixed_bytes => {
                const n: usize = @intCast(f.param);
                if (n > data.len - pos) return false;
                pos += n;
            },
            .len_u16_bytes, .len_u16_str => {
                if (2 > data.len - pos) return false;
                const n: usize = std.mem.readInt(u16, data[pos..][0..2], .big);
                pos += 2;
                if (n > data.len - pos) return false;
                pos += n;
            },
            .len_u32_bytes => {
                if (4 > data.len - pos) return false;
                const n: usize = std.mem.readInt(u32, data[pos..][0..4], .big);
                pos += 4;
                if (n > data.len - pos) return false;
                pos += n;
            },
            .varint_u64 => {
                _ = readVarintU64(data, &pos) orelse return false;
            },
        }
        offsets[idx] = @intCast(start);
        lengths[idx] = @intCast(pos - start);
    }
    if (exact_len and pos != data.len) return false;
    return true;
}

pub fn decodeOneBinField(module: Object, f: BinFieldDesc, data: []const u8, pos: *usize) Object {
    const kind: BinKind = @enumFromInt(f.kind);
    switch (kind) {
        .u8_ => {
            const v = readPrim(u8, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u16_be => {
            const v = readPrim(u16, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u16_le => {
            const v = readPrim(u16, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u32_be => {
            const v = readPrim(u32, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u32_le => {
            const v = readPrim(u32, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u64_be => {
            const v = readPrim(u64, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .u64_le => {
            const v = readPrim(u64, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
        .i8_ => {
            const v = readPrim(i8, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i16_be => {
            const v = readPrim(i16, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i16_le => {
            const v = readPrim(i16, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i32_be => {
            const v = readPrim(i32, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i32_le => {
            const v = readPrim(i32, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i64_be => {
            const v = readPrim(i64, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .i64_le => {
            const v = readPrim(i64, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromLongLong(v);
        },
        .f32_be => {
            const v = readPrim(f32, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyFloat_FromDouble(@floatCast(v));
        },
        .f32_le => {
            const v = readPrim(f32, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyFloat_FromDouble(@floatCast(v));
        },
        .f64_be => {
            const v = readPrim(f64, .big, data, pos) orelse return k.za_return_fallback(module);
            return py.PyFloat_FromDouble(v);
        },
        .f64_le => {
            const v = readPrim(f64, .little, data, pos) orelse return k.za_return_fallback(module);
            return py.PyFloat_FromDouble(v);
        },
        .bool_u8 => {
            const v = readPrim(u8, .big, data, pos) orelse return k.za_return_fallback(module);
            if (v > 1) return k.za_return_fallback(module);
            return k.za_return_bool(if (v == 1) 1 else 0);
        },
        .fixed_bytes => {
            const n: usize = @intCast(f.param);
            if (pos.* + n > data.len) return k.za_return_fallback(module);
            const p = pos.*;
            pos.* += n;
            return py.PyBytes_FromStringAndSize(data[p..].ptr, @intCast(n));
        },
        .len_u16_bytes => {
            const n: usize = readPrim(u16, .big, data, pos) orelse return k.za_return_fallback(module);
            if (pos.* + n > data.len) return k.za_return_fallback(module);
            const p = pos.*;
            pos.* += n;
            return py.PyBytes_FromStringAndSize(data[p..].ptr, @intCast(n));
        },
        .len_u16_str => {
            const n: usize = readPrim(u16, .big, data, pos) orelse return k.za_return_fallback(module);
            if (pos.* + n > data.len) return k.za_return_fallback(module);
            const p = pos.*;
            pos.* += n;
            return py.PyUnicode_FromStringAndSize(data[p..].ptr, @intCast(n));
        },
        .len_u32_bytes => {
            const n: usize = readPrim(u32, .big, data, pos) orelse return k.za_return_fallback(module);
            if (pos.* + n > data.len) return k.za_return_fallback(module);
            const p = pos.*;
            pos.* += n;
            return py.PyBytes_FromStringAndSize(data[p..].ptr, @intCast(n));
        },
        .u256_be => {
            if (pos.* + 32 > data.len) return k.za_return_fallback(module);
            const p = pos.*;
            pos.* += 32;
            return pythonU256(module, data[p..][0..32]);
        },
        .varint_u64 => {
            const v = readVarintU64(data, pos) orelse return k.za_return_fallback(module);
            return py.PyLong_FromUnsignedLongLong(v);
        },
    }
}

export fn za_bin_decode(
    module: Object,
    fields_ptr: [*]const BinFieldDesc,
    field_count: usize,
    names_ptr: ?[*]const Object,
    exact_len: c_int,
    as_dict: c_int,
    buf_obj: Object,
) Object {
    var ptr: [*]const u8 = undefined;
    var len: usize = 0;
    var view: py.Py_buffer = undefined;
    if (k.za_get_readonly_buffer(buf_obj, &ptr, &len, &view) != 0) {
        py.PyErr_Clear();
        return k.za_return_fallback(module);
    }
    defer k.za_release_buffer(&view);

    const data = ptr[0..len];
    const fields = fields_ptr[0..field_count];
    const fb = k.za_borrowed_fallback(module);
    var pos: usize = 0;

    if (as_dict != 0) {
        const names = names_ptr orelse return k.za_return_fallback(module);
        const dict = py.PyDict_New();
        if (dict == null) return null;
        for (fields, 0..) |f, idx| {
            const val = decodeOneBinField(module, f, data, &pos);
            if (val == null or val == fb) {
                py.Py_DecRef(dict);
                return val;
            }
            const rc = py.PyDict_SetItem(dict, names[idx], val);
            py.Py_DecRef(val);
            if (rc < 0) {
                py.Py_DecRef(dict);
                return null;
            }
        }
        if (exact_len != 0 and pos != data.len) {
            py.Py_DecRef(dict);
            return k.za_return_fallback(module);
        }
        return dict;
    } else {
        const tup = py.PyTuple_New(@intCast(field_count));
        if (tup == null) return null;
        for (fields, 0..) |f, idx| {
            const val = decodeOneBinField(module, f, data, &pos);
            if (val == null or val == fb) {
                py.Py_DecRef(tup);
                return val;
            }
            k.za_tuple_set_steal(tup, @intCast(idx), val);
        }
        if (exact_len != 0 and pos != data.len) {
            py.Py_DecRef(tup);
            return k.za_return_fallback(module);
        }
        return tup;
    }
}

export fn za_bin_scan_lazy(
    fields_ptr: [*]const BinFieldDesc,
    field_count: usize,
    exact_len: c_int,
    data_ptr: [*]const u8,
    data_len: usize,
    out_offsets: [*]u32,
    out_lengths: [*]u32,
) c_int {
    const ok = scanBinOffsets(
        fields_ptr[0..field_count],
        data_ptr[0..data_len],
        out_offsets[0..field_count],
        out_lengths[0..field_count],
        exact_len != 0,
    );
    return if (ok) 1 else 0;
}

export fn za_bin_decode_field_at(
    module: Object,
    field: BinFieldDesc,
    data_ptr: [*]const u8,
    data_len: usize,
    offset: u32,
) Object {
    var pos: usize = @intCast(offset);
    return decodeOneBinField(module, field, data_ptr[0..data_len], &pos);
}

/// Fused binary stream scan + aggregate: decodes a sequence of binary packets and sums
/// a selected numeric field (u8/u16/u32/u64/i64/f64) WITHOUT allocating ANY Python dicts or objects!
export fn za_bin_batch_sum_field(
    module: Object,
    fields_ptr: [*]const BinFieldDesc,
    field_count: usize,
    exact_len: c_int,
    target_idx: usize,
    list_obj: Object,
) Object {
    if (k.za_is_list_exact(list_obj) == 0 or target_idx >= field_count) {
        return k.za_return_fallback(module);
    }
    const n: usize = @intCast(py.PyList_Size(list_obj));
    const fields = fields_ptr[0..field_count];
    const target_kind: BinKind = @enumFromInt(fields[target_idx].kind);
    const is_float = (target_kind == .f32_be or target_kind == .f32_le or target_kind == .f64_be or target_kind == .f64_le);

    var acc_f: f64 = 0.0;
    var acc_i: i128 = 0;

    var off_stack: [64]u32 = undefined;
    var len_stack: [64]u32 = undefined;
    if (field_count > 64) return k.za_return_fallback(module);

    for (0..n) |i| {
        const item = k.za_list_get_borrowed(list_obj, @intCast(i));
        var ptr: [*]const u8 = undefined;
        var len: usize = 0;
        var view: py.Py_buffer = undefined;
        if (k.za_get_readonly_buffer(item, &ptr, &len, &view) != 0) {
            py.PyErr_Clear();
            return k.za_return_fallback(module);
        }
        defer k.za_release_buffer(&view);

        const data = ptr[0..len];
        if (!scanBinOffsets(fields, data, off_stack[0..field_count], len_stack[0..field_count], exact_len != 0)) {
            return k.za_return_fallback(module);
        }
        var pos: usize = @intCast(off_stack[target_idx]);
        switch (target_kind) {
            .u8_ => acc_i += readPrim(u8, .big, data, &pos).?,
            .u16_be => acc_i += readPrim(u16, .big, data, &pos).?,
            .u16_le => acc_i += readPrim(u16, .little, data, &pos).?,
            .u32_be => acc_i += readPrim(u32, .big, data, &pos).?,
            .u32_le => acc_i += readPrim(u32, .little, data, &pos).?,
            .u64_be => acc_i += readPrim(u64, .big, data, &pos).?,
            .u64_le => acc_i += readPrim(u64, .little, data, &pos).?,
            .i8_ => acc_i += readPrim(i8, .big, data, &pos).?,
            .i16_be => acc_i += readPrim(i16, .big, data, &pos).?,
            .i16_le => acc_i += readPrim(i16, .little, data, &pos).?,
            .i32_be => acc_i += readPrim(i32, .big, data, &pos).?,
            .i32_le => acc_i += readPrim(i32, .little, data, &pos).?,
            .i64_be => acc_i += readPrim(i64, .big, data, &pos).?,
            .i64_le => acc_i += readPrim(i64, .little, data, &pos).?,
            .varint_u64 => acc_i += readVarintU64(data, &pos).?,
            .f32_be => acc_f += @floatCast(readPrim(f32, .big, data, &pos).?),
            .f32_le => acc_f += @floatCast(readPrim(f32, .little, data, &pos).?),
            .f64_be => acc_f += readPrim(f64, .big, data, &pos).?,
            .f64_le => acc_f += readPrim(f64, .little, data, &pos).?,
            else => return k.za_return_fallback(module),
        }
    }
    if (is_float) return py.PyFloat_FromDouble(acc_f);
    if (acc_i >= std.math.minInt(i64) and acc_i <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc_i));
    }
    return k.za_return_fallback(module);
}
