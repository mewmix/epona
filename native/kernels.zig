const std = @import("std");
const simd = @import("core_simd.zig");

pub const py = @cImport({
    @cDefine("Py_LIMITED_API", "0x030B0000");
    @cInclude("Python.h");
});

pub const Object = [*c]py.PyObject;

// C helper shims exported by module_core.c (strictly Py_LIMITED_API 3.10+)
pub extern fn za_return_fallback(module: Object) Object;
pub extern fn za_borrowed_fallback(module: Object) Object;
pub extern fn za_return_none() Object;
pub extern fn za_borrowed_none() Object;
pub extern fn za_return_bool(v: c_int) Object;
pub extern fn za_inc_ref(o: Object) Object;
pub extern fn za_is_long_exact(o: Object) c_int;
pub extern fn za_is_bool(o: Object) c_int;
pub extern fn za_is_float_exact(o: Object) c_int;
pub extern fn za_is_unicode_exact(o: Object) c_int;
pub extern fn za_is_bytes_exact(o: Object) c_int;
pub extern fn za_is_list_exact(o: Object) c_int;
pub extern fn za_is_tuple_exact(o: Object) c_int;
pub extern fn za_is_dict_exact(o: Object) c_int;
pub extern fn za_is_unicode(o: Object) c_int;
pub extern fn za_is_verified_str(module: Object, o: Object) c_int;
pub extern fn za_new_verified_str(module: Object, ptr: [*]const u8, len: py.Py_ssize_t) Object;
pub extern fn za_list_get_borrowed(list: Object, idx: py.Py_ssize_t) Object;
pub extern fn za_list_set_steal(list: Object, idx: py.Py_ssize_t, item: Object) void;
pub extern fn za_tuple_get_borrowed(tup: Object, idx: py.Py_ssize_t) Object;
pub extern fn za_tuple_set_steal(tup: Object, idx: py.Py_ssize_t, item: Object) void;
pub extern fn za_dict_get_borrowed(dict: Object, key: Object) Object;
pub extern fn za_long_from_limbs(module: Object, limbs: [*]const u64, count: usize) Object;
pub extern fn za_get_readonly_buffer(obj: Object, out_ptr: *[*]const u8, out_len: *usize, out_view: *py.Py_buffer) c_int;
pub extern fn za_get_f64_contiguous_buffer(obj: Object, out_ptr: *[*]const u8, out_len: *usize, out_view: *py.Py_buffer) c_int;
pub extern fn za_release_buffer(view: *py.Py_buffer) void;
pub extern fn za_set_value_error(msg: [*:0]const u8) Object;
pub extern fn za_set_type_error(msg: [*:0]const u8) Object;
pub extern fn za_set_memory_error(msg: [*:0]const u8) Object;
pub extern fn za_unicode_decode_error_matches() c_int;

pub fn valueError(msg: [:0]const u8) Object {
    return za_set_value_error(msg.ptr);
}

pub fn typeError(msg: [:0]const u8) Object {
    return za_set_type_error(msg.ptr);
}

pub fn memoryError(msg: [:0]const u8) Object {
    return za_set_memory_error(msg.ptr);
}

/// Helper: extract exact Python int into i64 (rejecting bool and >64-bit ints).
pub inline fn extractExactI64(obj: Object) ?i64 {
    if (za_is_long_exact(obj) == 0) return null;
    var overflow: c_int = 0;
    const v = py.PyLong_AsLongLongAndOverflow(obj, &overflow);
    if (overflow != 0) return null;
    if (v == -1 and py.PyErr_Occurred() != null) {
        py.PyErr_Clear();
        return null;
    }
    return @intCast(v);
}

/// Helper: extract Python float OR exact int as f64 (matching Python numeric promotion).
pub inline fn extractNumberF64(obj: Object) ?f64 {
    if (za_is_float_exact(obj) != 0) {
        return py.PyFloat_AsDouble(obj);
    }
    if (za_is_long_exact(obj) != 0) {
        var overflow: c_int = 0;
        const v = py.PyLong_AsLongLongAndOverflow(obj, &overflow);
        if (overflow == 0 and !(v == -1 and py.PyErr_Occurred() != null)) {
            return @floatFromInt(v);
        }
        py.PyErr_Clear();
        const d = py.PyLong_AsDouble(obj);
        if (d == -1.0 and py.PyErr_Occurred() != null) {
            py.PyErr_Clear();
            return null;
        }
        return d;
    }
    return null;
}

/// Helper: extract exact float only.
pub inline fn extractExactF64(obj: Object) ?f64 {
    if (za_is_float_exact(obj) == 0) return null;
    return py.PyFloat_AsDouble(obj);
}

pub fn boxRangeSum(value: i256) Object {
    if (value >= std.math.minInt(i64) and value <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(value));
    }
    // Base 16 is exempt from CPython's decimal conversion digit limit.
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

export fn za_try_range_sum_0(module: Object, stop_obj: Object) Object {
    const stop: i128 = extractExactI64(stop_obj) orelse return za_return_fallback(module);
    if (stop <= 0) return py.PyLong_FromLongLong(0);
    return boxRangeSum(@divExact(stop * (stop - 1), 2));
}

fn triangle(count: u64) u128 {
    return @as(u128, count) * (count - 1) / 2;
}

fn divModWide(numerator: u128, divisor: u64) struct { quotient: u128, remainder: u64 } {
    if (numerator <= std.math.maxInt(u64)) {
        const value: u64 = @intCast(numerator);
        return .{ .quotient = value / divisor, .remainder = value % divisor };
    }
    if (std.math.isPowerOfTwo(divisor)) {
        return .{ .quotient = numerator >> @ctz(divisor), .remainder = @as(u64, @truncate(numerator)) & (divisor - 1) };
    }
    // Long division on the low word after dividing the high word. The
    // remainder is below divisor <= 2^63, so shifting it left fits u64.
    const high: u64 = @truncate(numerator >> 64);
    const low: u64 = @truncate(numerator);
    const high_quotient = high / divisor;
    var remainder = high % divisor;
    var low_quotient: u64 = 0;
    var bit: usize = 64;
    while (bit > 0) {
        bit -= 1;
        remainder = (remainder << 1) | ((low >> @as(u6, @intCast(bit))) & 1);
        low_quotient <<= 1;
        if (remainder >= divisor) {
            remainder -= divisor;
            low_quotient |= 1;
        }
    }
    return .{ .quotient = (@as(u128, high_quotient) << 64) | low_quotient, .remainder = remainder };
}

fn normalizeFloor(numerator: i128, modulus: u64) struct { quotient: i128, remainder: u64 } {
    const norm = divModWide(@abs(numerator), modulus);
    const quotient: i128 = @intCast(norm.quotient);
    if (numerator >= 0) return .{ .quotient = quotient, .remainder = norm.remainder };
    if (norm.remainder == 0) return .{ .quotient = -quotient, .remainder = 0 };
    return .{ .quotient = -quotient - 1, .remainder = modulus - norm.remainder };
}

fn nonnegativeFloorSum(count: u64, modulus: u64, slope: u64, intercept: u64) u128 {
    var n = count;
    var m = modulus;
    var a = slope;
    var b = intercept;
    var sum: u128 = 0;
    while (true) {
        // Peel full quotients, leaving only the lattice points below the
        // normalized line. a < m <= 2^63 and n < 2^64 at this point.
        if (a >= m) {
            sum += triangle(n) * (a / m);
            a %= m;
        }
        if (b >= m) {
            sum += @as(u128, n) * (b / m);
            b %= m;
        }
        const height = @as(u128, a) * n + b;
        if (height < m) return sum;
        // Transpose the remaining lattice. After reduction the modulus
        // decreases like Euclid. a != 0 since height >= m and b < m.
        const next = divModWide(height, m);
        n = @intCast(next.quotient);
        b = next.remainder;
        std.mem.swap(u64, &m, &a);
    }
}

fn boxFloorSumValue(
    module: Object,
    count: u64,
    start: i128,
    step: i128,
    scale: i64,
    bias: i64,
    seed: i64,
    divisor: i128,
) Object {
    const modulus: u64 = @intCast(@abs(divisor));
    if (modulus == 0) return za_return_fallback(module);
    // Substitute index = start + step*k and make the divisor positive.
    const sign: i128 = if (divisor < 0) -1 else 1;
    const slope = normalizeFloor(sign * @as(i128, scale) * step, modulus);
    const intercept = normalizeFloor(sign * (@as(i128, scale) * start + bias), modulus);
    const initial = @as(i256, seed) + @as(i256, triangle(count)) * slope.quotient +
        @as(i256, count) * intercept.quotient;
    const residual = nonnegativeFloorSum(count, modulus, slope.remainder, intercept.remainder);
    return boxRangeSum(initial + @as(i256, residual));
}

fn evalAffineValues(
    module: Object,
    start: i128,
    stop: i128,
    step: i128,
    scale: i64,
    bias: i64,
    seed: i64,
    maybe_divisor: ?i64,
) Object {
    // Replay zero steps for the exact exception. Empty loops must return the
    // original accumulator object, including bytecode constants.
    if (step == 0 or (step > 0 and start >= stop) or (step < 0 and start <= stop)) {
        return za_return_fallback(module);
    }
    const distance: u64 = @intCast(@abs(stop - start));
    const stride: u64 = @intCast(@abs(step));
    const count = (distance - 1) / stride + 1;
    if (maybe_divisor) |divisor| {
        return boxFloorSumValue(module, count, start, step, scale, bias, seed, divisor);
    }
    const last = start + @as(i128, count - 1) * step;
    const endpoints = start + last;
    // When count is odd, last-start is even and therefore so is start+last.
    const indices = if (count % 2 == 0)
        @as(i128, count / 2) * endpoints
    else
        @as(i128, count) * @divExact(endpoints, 2);
    // The absolute index sum is less than 2^127. Multiplying by an i64
    // coefficient and adding the bias for every index fits comfortably in i256.
    return boxRangeSum(seed + @as(i256, indices) * scale + @as(i256, count) * bias);
}

pub const ZaAffinePlan = extern struct {
    lit: [7]i64,
    arg_idx: [7]i8,
    has_divisor: u8,
};

inline fn evalPlanOperand(
    plan: *const ZaAffinePlan,
    slot: usize,
    args: [*]const Object,
    nargs: py.Py_ssize_t,
) ?i64 {
    const idx = plan.arg_idx[slot];
    if (idx < 0) return plan.lit[slot];
    const ui: usize = @intCast(idx);
    if (ui >= @as(usize, @intCast(nargs))) return null;
    return extractExactI64(args[ui]);
}

export fn za_try_affine_plan(
    module: Object,
    plan: *const ZaAffinePlan,
    args: [*]const Object,
    nargs: py.Py_ssize_t,
) Object {
    if (nargs < 0) return za_return_fallback(module);
    const start: i128 = evalPlanOperand(plan, 0, args, nargs) orelse return za_return_fallback(module);
    const stop: i128 = evalPlanOperand(plan, 1, args, nargs) orelse return za_return_fallback(module);
    const step: i128 = evalPlanOperand(plan, 2, args, nargs) orelse return za_return_fallback(module);
    if (step == 0 or (step > 0 and start >= stop) or (step < 0 and start <= stop)) {
        return za_return_fallback(module);
    }
    const scale = evalPlanOperand(plan, 3, args, nargs) orelse return za_return_fallback(module);
    const bias = evalPlanOperand(plan, 4, args, nargs) orelse return za_return_fallback(module);
    const seed = evalPlanOperand(plan, 5, args, nargs) orelse return za_return_fallback(module);
    const maybe_divisor: ?i64 = if (plan.has_divisor != 0)
        (evalPlanOperand(plan, 6, args, nargs) orelse return za_return_fallback(module))
    else
        null;
    return evalAffineValues(module, start, stop, step, scale, bias, seed, maybe_divisor);
}

export fn za_try_affine_range_sum(
    module: Object,
    start_obj: Object,
    stop_obj: Object,
    step_obj: Object,
    scale_obj: Object,
    bias_obj: Object,
    seed_obj: Object,
    divisor_obj: Object,
) Object {
    const start: i128 = extractExactI64(start_obj) orelse return za_return_fallback(module);
    const stop: i128 = extractExactI64(stop_obj) orelse return za_return_fallback(module);
    const step: i128 = extractExactI64(step_obj) orelse return za_return_fallback(module);
    if (step == 0 or (step > 0 and start >= stop) or (step < 0 and start <= stop)) {
        return za_return_fallback(module);
    }
    const scale = extractExactI64(scale_obj) orelse return za_return_fallback(module);
    const bias = extractExactI64(bias_obj) orelse return za_return_fallback(module);
    const seed = extractExactI64(seed_obj) orelse return za_return_fallback(module);
    const maybe_divisor: ?i64 = if (divisor_obj != null)
        (extractExactI64(divisor_obj) orelse return za_return_fallback(module))
    else
        null;
    return evalAffineValues(module, start, stop, step, scale, bias, seed, maybe_divisor);
}

// ============================================================================
// Tier 1 Kernel: SIMD Hex, ASCII, Byte Ops & Zero-Copy Buffer Ops
// ============================================================================

export fn za_try_unhex(module: Object, arg: Object, allow_0x: c_int) Object {
    var slice: []const u8 = undefined;
    var view: py.Py_buffer = undefined;
    var has_buf = false;
    defer if (has_buf) za_release_buffer(&view);

    if (za_is_unicode_exact(arg) != 0) {
        var sz: py.Py_ssize_t = 0;
        const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
        if (ptr == null) return null;
        slice = ptr[0..@intCast(sz)];
    } else if (za_is_bytes_exact(arg) != 0) {
        var ptr: [*c]u8 = null;
        var sz: py.Py_ssize_t = 0;
        if (py.PyBytes_AsStringAndSize(arg, &ptr, &sz) < 0) return null;
        slice = ptr[0..@intCast(sz)];
    } else {
        var ptr: [*]const u8 = undefined;
        var len: usize = 0;
        if (za_get_readonly_buffer(arg, &ptr, &len, &view) != 0) {
            py.PyErr_Clear();
            return za_return_fallback(module);
        }
        has_buf = true;
        slice = ptr[0..len];
    }

    if (allow_0x != 0) {
        slice = simd.strip0x(slice);
    }
    if ((slice.len & 1) != 0) return za_return_fallback(module);

    const out_len = slice.len / 2;
    const result = py.PyBytes_FromStringAndSize(null, @intCast(out_len));
    if (result == null) return null;
    const out_ptr = py.PyBytes_AsString(result);
    if (simd.unhex(slice, out_ptr[0..out_len])) {
        return result;
    }
    py.Py_DecRef(result);
    return za_return_fallback(module);
}

export fn za_try_hex_encode(module: Object, arg: Object) Object {
    var ptr: [*]const u8 = undefined;
    var len: usize = 0;
    var view: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(arg, &ptr, &len, &view) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&view);

    const out_len = len * 2;
    const result = py.PyBytes_FromStringAndSize(null, @intCast(out_len));
    if (result == null) return null;
    const out_ptr = py.PyBytes_AsString(result);
    simd.hexEncode(ptr[0..len], out_ptr[0..out_len]);
    return result;
}

export fn za_try_is_ascii(module: Object, arg: Object) Object {
    if (za_is_unicode_exact(arg) != 0) {
        var sz: py.Py_ssize_t = 0;
        const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
        if (ptr == null) return null;
        return za_return_bool(if (simd.isAscii(ptr[0..@intCast(sz)])) 1 else 0);
    }
    var ptr: [*]const u8 = undefined;
    var len: usize = 0;
    var view: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(arg, &ptr, &len, &view) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&view);
    return za_return_bool(if (simd.isAscii(ptr[0..len])) 1 else 0);
}

export fn za_try_count_byte(module: Object, arg: Object, needle_in: c_int) Object {
    if (needle_in < 0 or needle_in > 255) return za_return_fallback(module);
    var ptr: [*]const u8 = undefined;
    var len: usize = 0;
    var view: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(arg, &ptr, &len, &view) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&view);
    const n = simd.countByte(ptr[0..len], @intCast(needle_in));
    return py.PyLong_FromUnsignedLongLong(@intCast(n));
}

export fn za_try_xor_bytes(module: Object, data_obj: Object, key_obj: Object) Object {
    var dptr: [*]const u8 = undefined;
    var dlen: usize = 0;
    var dview: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(data_obj, &dptr, &dlen, &dview) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&dview);

    var kptr: [*]const u8 = undefined;
    var klen: usize = 0;
    var kview: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(key_obj, &kptr, &klen, &kview) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&kview);

    if (klen == 0) return za_return_fallback(module);
    const result = py.PyBytes_FromStringAndSize(null, @intCast(dlen));
    if (result == null) return null;
    const out_ptr = py.PyBytes_AsString(result);

    // Release GIL only when both buffers are provably immutable exact bytes!
    if (dlen >= 16384 and za_is_bytes_exact(data_obj) != 0 and za_is_bytes_exact(key_obj) != 0) {
        const save = py.PyEval_SaveThread();
        simd.xorRepeating(dptr[0..dlen], kptr[0..klen], out_ptr[0..dlen]);
        py.PyEval_RestoreThread(save);
    } else {
        simd.xorRepeating(dptr[0..dlen], kptr[0..klen], out_ptr[0..dlen]);
    }
    return result;
}

export fn za_try_byte_freq(module: Object, data_obj: Object) Object {
    var dptr: [*]const u8 = undefined;
    var dlen: usize = 0;
    var dview: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(data_obj, &dptr, &dlen, &dview) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&dview);

    var counts: [256]u64 = undefined;
    if (dlen >= 16384 and za_is_bytes_exact(data_obj) != 0) {
        const save = py.PyEval_SaveThread();
        simd.byteFrequency(dptr[0..dlen], &counts);
        py.PyEval_RestoreThread(save);
    } else {
        simd.byteFrequency(dptr[0..dlen], &counts);
    }
    const out = py.PyList_New(256);
    if (out == null) return null;
    for (counts, 0..) |c, i| {
        const v = py.PyLong_FromUnsignedLongLong(c);
        if (v == null) {
            py.Py_DecRef(out);
            return null;
        }
        za_list_set_steal(out, @intCast(i), v);
    }
    return out;
}

// ============================================================================
// Tier 1 Kernel: Numeric List & Zero-Copy Buffer Reductions / Fused Pipelines
// ============================================================================

/// Guarded sum(xs) for homogeneous list[int] or list[float] (strict Python semantics!).
/// Falls back on non-list, mixed types, bool elements, or >64-bit integer overflow.
export fn za_try_sum_list(module: Object, list_obj: Object) Object {
    if (za_is_list_exact(list_obj) == 0) return za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    if (n == 0) return py.PyLong_FromLongLong(0);

    const first = za_list_get_borrowed(list_obj, 0);
    if (za_is_long_exact(first) != 0) {
        var acc: i128 = 0;
        for (0..n) |i| {
            const item = za_list_get_borrowed(list_obj, @intCast(i));
            const v = extractExactI64(item) orelse return za_return_fallback(module);
            acc += @as(i128, v);
        }
        if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
            return py.PyLong_FromLongLong(@intCast(acc));
        }
        return za_return_fallback(module);
    }
    // CPython versions differ in float builtin sum semantics.
    return za_return_fallback(module);
}

/// Guarded dot product `sum(a * b for a, b in zip(xs, ys))` for list[int] or list[float].
export fn za_try_dot_list(module: Object, xs_obj: Object, ys_obj: Object) Object {
    if (za_is_list_exact(xs_obj) == 0 or za_is_list_exact(ys_obj) == 0) return za_return_fallback(module);
    const nx: usize = @intCast(py.PyList_Size(xs_obj));
    const ny: usize = @intCast(py.PyList_Size(ys_obj));
    const n = @min(nx, ny);
    if (n == 0) return py.PyLong_FromLongLong(0);

    const x0 = za_list_get_borrowed(xs_obj, 0);
    const y0 = za_list_get_borrowed(ys_obj, 0);
    if (za_is_long_exact(x0) != 0 and za_is_long_exact(y0) != 0) {
        var acc: i128 = 0;
        for (0..n) |i| {
            const xv = extractExactI64(za_list_get_borrowed(xs_obj, @intCast(i))) orelse return za_return_fallback(module);
            const yv = extractExactI64(za_list_get_borrowed(ys_obj, @intCast(i))) orelse return za_return_fallback(module);
            const prod = @as(i128, xv) * @as(i128, yv);
            const next = @addWithOverflow(acc, prod);
            if (next[1] != 0) return za_return_fallback(module);
            acc = next[0];
        }
        if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
            return py.PyLong_FromLongLong(@intCast(acc));
        }
        return za_return_fallback(module);
    }
    if ((za_is_float_exact(x0) != 0 or za_is_long_exact(x0) != 0) and
        (za_is_float_exact(y0) != 0 or za_is_long_exact(y0) != 0))
    {
        var acc: f64 = 0.0;
        var has_float = false;
        for (0..n) |i| {
            const xi = za_list_get_borrowed(xs_obj, @intCast(i));
            const yi = za_list_get_borrowed(ys_obj, @intCast(i));
            if (za_is_float_exact(xi) != 0 or za_is_float_exact(yi) != 0) has_float = true;
            const xv = extractNumberF64(xi) orelse return za_return_fallback(module);
            const yv = extractNumberF64(yi) orelse return za_return_fallback(module);
            acc += xv * yv;
        }
        if (!has_float) return za_return_fallback(module);
        return py.PyFloat_FromDouble(acc);
    }
    return za_return_fallback(module);
}

/// Fused map-filter-reduce over list[float]/list[int]:
///   sum(scale * x + bias for x in xs if x > threshold)
/// Eliminates ALL intermediate Python lists & boxed floats/ints!
export fn za_try_fused_filter_affine_sum(
    module: Object,
    list_obj: Object,
    cmp_op: c_int, // 0=none, 1=>, 2=>=, 3=<, 4=<=, 5===, 6=!=
    threshold: f64,
    scale: f64,
    bias: f64,
) Object {
    if (za_is_list_exact(list_obj) == 0) return za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    var acc: f64 = 0.0;
    for (0..n) |i| {
        const v = extractNumberF64(za_list_get_borrowed(list_obj, @intCast(i))) orelse return za_return_fallback(module);
        const keep = switch (cmp_op) {
            0 => true,
            1 => v > threshold,
            2 => v >= threshold,
            3 => v < threshold,
            4 => v <= threshold,
            5 => v == threshold,
            6 => v != threshold,
            else => return za_return_fallback(module),
        };
        if (keep) {
            acc += scale * v + bias;
        }
    }
    return py.PyFloat_FromDouble(acc);
}

/// Fused integer filter-map-reduce:
///   sum(scale * x + bias for x in xs if pred(x, threshold))
export fn za_try_fused_filter_affine_sum_i64(
    module: Object,
    list_obj: Object,
    cmp_op: c_int, // 0=none, 1=>, 2=>=, 3=<, 4=<=, 5===, 6=!=, 7=(x%mod==rem)
    threshold: i64,
    scale: i64,
    bias: i64,
    mod_val: i64,
) Object {
    const info = getSeqLenAndKind(list_obj) orelse return za_return_fallback(module);
    var acc: i128 = 0;
    for (0..info.len) |i| {
        const v = extractExactI64(getSeqItem(list_obj, info.is_list, i)) orelse return za_return_fallback(module);
        const keep = switch (cmp_op) {
            0 => true,
            1 => v > threshold,
            2 => v >= threshold,
            3 => v < threshold,
            4 => v <= threshold,
            5 => v == threshold,
            6 => v != threshold,
            7 => blk: {
                const m = simd.pyModI64(v, mod_val) orelse return za_return_fallback(module);
                break :blk m == threshold;
            },
            else => return za_return_fallback(module),
        };
        if (keep) {
            const term = @as(i128, scale) * @as(i128, v) + @as(i128, bias);
            const next = @addWithOverflow(acc, term);
            if (next[1] != 0) return za_return_fallback(module);
            acc = next[0];
        }
    }
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

/// Fused affine map: [scale * x + bias for x in xs] -> list[float]
export fn za_try_affine_map_f64(module: Object, list_obj: Object, scale: f64, bias: f64) Object {
    if (za_is_list_exact(list_obj) == 0) return za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    // Validate and unbox to native scratch buffer before allocating output list (zero partial side effects on guard fail!)
    const alloc = std.heap.c_allocator;
    var stack_buf: [256]f64 = undefined;
    var heap_buf: ?[]f64 = null;
    const vals: []f64 = if (n <= stack_buf.len) stack_buf[0..n] else blk: {
        heap_buf = alloc.alloc(f64, n) catch {
            return memoryError("out of memory");
        };
        break :blk heap_buf.?;
    };
    defer if (heap_buf) |b| alloc.free(b);

    for (0..n) |i| {
        const v = extractNumberF64(za_list_get_borrowed(list_obj, @intCast(i))) orelse return za_return_fallback(module);
        vals[i] = scale * v + bias;
    }
    const out = py.PyList_New(@intCast(n));
    if (out == null) return null;
    for (vals, 0..) |v, i| {
        const fobj = py.PyFloat_FromDouble(v);
        if (fobj == null) {
            py.Py_DecRef(out);
            return null;
        }
        za_list_set_steal(out, @intCast(i), fobj);
    }
    return out;
}

/// Guarded statistics: (mean, variance) in single native pass (Welford or two-pass exact).
export fn za_try_mean_var_f64(module: Object, list_obj: Object, ddof: c_int) Object {
    if (za_is_list_exact(list_obj) == 0) return za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    if (n == 0 or (ddof != 0 and n <= @as(usize, @intCast(ddof)))) return za_return_fallback(module);

    const alloc = std.heap.c_allocator;
    var stack_buf: [256]f64 = undefined;
    var heap_buf: ?[]f64 = null;
    const vals: []f64 = if (n <= stack_buf.len) stack_buf[0..n] else blk: {
        heap_buf = alloc.alloc(f64, n) catch {
            return memoryError("out of memory");
        };
        break :blk heap_buf.?;
    };
    defer if (heap_buf) |b| alloc.free(b);

    var sum: f64 = 0.0;
    for (0..n) |i| {
        const v = extractNumberF64(za_list_get_borrowed(list_obj, @intCast(i))) orelse return za_return_fallback(module);
        vals[i] = v;
        sum += v;
    }
    const nf: f64 = @floatFromInt(n);
    const mean = sum / nf;
    var sq_sum: f64 = 0.0;
    for (vals) |v| {
        const d = v - mean;
        sq_sum += d * d;
    }
    const denom: f64 = @floatFromInt(@as(i64, @intCast(n)) - @as(i64, ddof));
    const variance = sq_sum / denom;

    const tup = py.PyTuple_New(2);
    if (tup == null) return null;
    const m_obj = py.PyFloat_FromDouble(mean);
    const v_obj = py.PyFloat_FromDouble(variance);
    if (m_obj == null or v_obj == null) {
        if (m_obj != null) py.Py_DecRef(m_obj);
        if (v_obj != null) py.Py_DecRef(v_obj);
        py.Py_DecRef(tup);
        return null;
    }
    za_tuple_set_steal(tup, 0, m_obj);
    za_tuple_set_steal(tup, 1, v_obj);
    return tup;
}

/// Zero-copy buffer f64 dot product (strictly validated 1D C-contiguous native f64 buffers).
export fn za_try_buffer_dot_f64(module: Object, a_obj: Object, b_obj: Object) Object {
    var aptr: [*]const u8 = undefined;
    var alen: usize = 0;
    var aview: py.Py_buffer = undefined;
    if (za_get_f64_contiguous_buffer(a_obj, &aptr, &alen, &aview) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&aview);

    var bptr: [*]const u8 = undefined;
    var blen: usize = 0;
    var bview: py.Py_buffer = undefined;
    if (za_get_f64_contiguous_buffer(b_obj, &bptr, &blen, &bview) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&bview);

    if (alen != blen or (alen % 8) != 0) return za_return_fallback(module);
    if (@intFromPtr(aptr) % 8 != 0 or @intFromPtr(bptr) % 8 != 0) return za_return_fallback(module);

    const n = alen / 8;
    const xs: [*]const f64 = @ptrCast(@alignCast(aptr));
    const ys: [*]const f64 = @ptrCast(@alignCast(bptr));
    // Keep GIL held: read-only buffer views (array('d'), memoryview, numpy) may alias mutable backing storage.
    const acc: f64 = simd.dotF64Exact(xs[0..n], ys[0..n]);
    return py.PyFloat_FromDouble(acc);
}

// ============================================================================
// GIL-Free Parallel Batch Unhex (demonstrating safe native thread pool)
// ============================================================================

const SliceRef = struct { ptr: [*]const u8, len: usize };
const OutBuf = struct { ptr: [*]u8, len: usize };

fn unhexWorker(ins: []const SliceRef, outs: []const OutBuf, ok: *std.atomic.Value(u8)) void {
    for (ins, outs) |src, dst| {
        if (!simd.unhex(src.ptr[0..src.len], dst.ptr[0..dst.len])) {
            ok.store(0, .release);
            return;
        }
    }
}

export fn za_try_parallel_unhex_batch(module: Object, list_obj: Object, num_threads_in: c_int) Object {
    if (za_is_list_exact(list_obj) == 0) return za_return_fallback(module);
    const n: usize = @intCast(py.PyList_Size(list_obj));
    if (n == 0) return py.PyList_New(0);

    const alloc = std.heap.c_allocator;
    const ins = alloc.alloc(SliceRef, n) catch return py.PyErr_NoMemory();
    defer alloc.free(ins);
    const outs = alloc.alloc(OutBuf, n) catch return py.PyErr_NoMemory();
    defer alloc.free(outs);
    // Retain strong references to every immutable str owner until worker completion and GIL re-acquire!
    const owners = alloc.alloc(Object, n) catch return py.PyErr_NoMemory();
    var owned_count: usize = 0;
    defer {
        for (owners[0..owned_count]) |o| py.Py_DecRef(o);
        alloc.free(owners);
    }

    const out_list = py.PyList_New(@intCast(n));
    if (out_list == null) return null;

    for (0..n) |i| {
        const item = za_list_get_borrowed(list_obj, @intCast(i));
        if (za_is_unicode_exact(item) == 0) {
            py.Py_DecRef(out_list);
            return za_return_fallback(module);
        }
        owners[owned_count] = za_inc_ref(item);
        owned_count += 1;
        var sz: py.Py_ssize_t = 0;
        const ptr = py.PyUnicode_AsUTF8AndSize(item, &sz);
        if (ptr == null) {
            py.Py_DecRef(out_list);
            return null;
        }
        const s = simd.strip0x(ptr[0..@intCast(sz)]);
        if ((s.len & 1) != 0) {
            py.Py_DecRef(out_list);
            return za_return_fallback(module);
        }
        ins[i] = .{ .ptr = s.ptr, .len = s.len };
        const bobj = py.PyBytes_FromStringAndSize(null, @intCast(s.len / 2));
        if (bobj == null) {
            py.Py_DecRef(out_list);
            return null;
        }
        outs[i] = .{ .ptr = py.PyBytes_AsString(bobj), .len = s.len / 2 };
        za_list_set_steal(out_list, @intCast(i), bobj);
    }

    const threads: usize = if (num_threads_in <= 0)
        @max(1, std.Thread.getCpuCount() catch 1)
    else
        @intCast(num_threads_in);

    var ok_val = std.atomic.Value(u8).init(1);
    const save = py.PyEval_SaveThread();
    if (threads <= 1 or n < 64) {
        unhexWorker(ins, outs, &ok_val);
    } else {
        const t = @min(threads, n);
        if (simd.getThreadPool(t)) |pool| {
            var wg: std.Thread.WaitGroup = .{};
            const chunk = (n + t - 1) / t;
            var start: usize = 0;
            while (start < n) : (start += chunk) {
                const end = @min(start + chunk, n);
                pool.spawnWg(&wg, unhexWorker, .{ ins[start..end], outs[start..end], &ok_val });
            }
            pool.waitAndWork(&wg);
        } else |_| {
            unhexWorker(ins, outs, &ok_val);
        }
    }
    py.PyEval_RestoreThread(save);

    if (ok_val.load(.acquire) == 0) {
        py.Py_DecRef(out_list);
        return za_return_fallback(module);
    }
    return out_list;
}

// ============================================================================
// Provenance-Carrying VerifiedStr Validation (Generalized from VerifiedAddress)
// ============================================================================

export fn za_validate_ascii_str(module: Object, arg: Object, emit_verified: c_int) Object {
    // O(1) provenance bypass: Py_IS_TYPE pointer equality check!
    if (za_is_verified_str(module, arg) != 0) {
        return za_inc_ref(arg);
    }
    if (za_is_unicode_exact(arg) == 0) return za_return_fallback(module);
    var sz: py.Py_ssize_t = 0;
    const ptr = py.PyUnicode_AsUTF8AndSize(arg, &sz);
    if (ptr == null) return null;
    if (!simd.isAscii(ptr[0..@intCast(sz)])) return za_return_fallback(module);
    if (emit_verified != 0) {
        return za_new_verified_str(module, ptr, sz);
    }
    return za_inc_ref(arg);
}

// ============================================================================
// Tier 3 Structural Precompiled Kernel Family (list/tuple/bytes, zero compile)
// ============================================================================

inline fn getSeqLenAndKind(obj: Object) ?struct { len: usize, is_list: bool } {
    if (za_is_list_exact(obj) != 0) {
        return .{ .len = @intCast(py.PyList_Size(obj)), .is_list = true };
    }
    if (za_is_tuple_exact(obj) != 0) {
        return .{ .len = @intCast(py.PyTuple_Size(obj)), .is_list = false };
    }
    return null;
}

inline fn getSeqItem(obj: Object, is_list: bool, idx: usize) Object {
    return if (is_list) za_list_get_borrowed(obj, @intCast(idx)) else za_tuple_get_borrowed(obj, @intCast(idx));
}

export fn za_try_sum_i64_seq(module: Object, seq_obj: Object, init_val: i64) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    var acc: i128 = @as(i128, init_val);
    for (0..info.len) |i| {
        const v = extractExactI64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
        acc += @as(i128, v);
    }
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

export fn za_try_sum_f64_loop(module: Object, seq_obj: Object, init_val: f64) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    var acc: f64 = init_val;
    for (0..info.len) |i| {
        const v = extractExactF64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
        acc += v;
    }
    return py.PyFloat_FromDouble(acc);
}

export fn za_try_dot_i64_loop(module: Object, xs_obj: Object, ys_obj: Object, init_val: i64) Object {
    const ix = getSeqLenAndKind(xs_obj) orelse return za_return_fallback(module);
    const iy = getSeqLenAndKind(ys_obj) orelse return za_return_fallback(module);
    const n = @min(ix.len, iy.len);
    var acc: i128 = @as(i128, init_val);
    for (0..n) |i| {
        const xv = extractExactI64(getSeqItem(xs_obj, ix.is_list, i)) orelse return za_return_fallback(module);
        const yv = extractExactI64(getSeqItem(ys_obj, iy.is_list, i)) orelse return za_return_fallback(module);
        const prod = @as(i128, xv) * @as(i128, yv);
        const next = @addWithOverflow(acc, prod);
        if (next[1] != 0) return za_return_fallback(module);
        acc = next[0];
    }
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

export fn za_try_dot_f64_loop(module: Object, xs_obj: Object, ys_obj: Object, init_val: f64) Object {
    const ix = getSeqLenAndKind(xs_obj) orelse return za_return_fallback(module);
    const iy = getSeqLenAndKind(ys_obj) orelse return za_return_fallback(module);
    const n = @min(ix.len, iy.len);
    var acc: f64 = init_val;
    for (0..n) |i| {
        const xv = extractExactF64(getSeqItem(xs_obj, ix.is_list, i)) orelse return za_return_fallback(module);
        const yv = extractExactF64(getSeqItem(ys_obj, iy.is_list, i)) orelse return za_return_fallback(module);
        acc += xv * yv;
    }
    return py.PyFloat_FromDouble(acc);
}

inline fn cmpI64(v: i64, cmp_op: c_int, thresh: i64) ?bool {
    return switch (cmp_op) {
        0 => true,
        1 => v > thresh,
        2 => v >= thresh,
        3 => v < thresh,
        4 => v <= thresh,
        5 => v == thresh,
        6 => v != thresh,
        else => null,
    };
}

inline fn cmpF64(v: f64, cmp_op: c_int, thresh: f64) ?bool {
    return switch (cmp_op) {
        0 => true,
        1 => v > thresh,
        2 => v >= thresh,
        3 => v < thresh,
        4 => v <= thresh,
        5 => v == thresh,
        6 => v != thresh,
        else => null,
    };
}

/// Streaming early-exit search: never touches elements past the first match!
export fn za_try_first_index_cmp_i64(
    module: Object,
    seq_obj: Object,
    cmp_op: c_int,
    thresh: i64,
    start_val: i64,
    default_val: i64,
) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    var idx_out: i64 = start_val;
    for (0..info.len) |i| {
        const v = extractExactI64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
        const hit = cmpI64(v, cmp_op, thresh) orelse return za_return_fallback(module);
        if (hit) {
            return py.PyLong_FromLongLong(idx_out);
        }
        const next = @addWithOverflow(idx_out, @as(i64, 1));
        if (next[1] != 0) return za_return_fallback(module);
        idx_out = next[0];
    }
    return py.PyLong_FromLongLong(default_val);
}

export fn za_try_count_cmp_i64(
    module: Object,
    seq_obj: Object,
    cmp_op: c_int,
    thresh: i64,
    init_val: i64,
    step_val: i64,
) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    var acc: i128 = @as(i128, init_val);
    const step128: i128 = @as(i128, step_val);
    for (0..info.len) |i| {
        const v = extractExactI64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
        const hit = cmpI64(v, cmp_op, thresh) orelse return za_return_fallback(module);
        if (hit) acc += step128;
    }
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

export fn za_try_count_cmp_f64(
    module: Object,
    seq_obj: Object,
    cmp_op: c_int,
    thresh: f64,
    init_val: i64,
    step_val: i64,
) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    var acc: i128 = @as(i128, init_val);
    const step128: i128 = @as(i128, step_val);
    for (0..info.len) |i| {
        const v = extractExactF64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
        const hit = cmpF64(v, cmp_op, thresh) orelse return za_return_fallback(module);
        if (hit) acc += step128;
    }
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

export fn za_try_minmax_i64_seq(module: Object, seq_obj: Object, is_max: c_int) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    if (info.len == 0) return za_return_fallback(module);
    var best = extractExactI64(getSeqItem(seq_obj, info.is_list, 0)) orelse return za_return_fallback(module);
    if (is_max != 0) {
        for (1..info.len) |i| {
            const v = extractExactI64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
            if (v > best) best = v;
        }
    } else {
        for (1..info.len) |i| {
            const v = extractExactI64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
            if (v < best) best = v;
        }
    }
    return py.PyLong_FromLongLong(best);
}

export fn za_try_minmax_f64_seq(module: Object, seq_obj: Object, is_max: c_int) Object {
    const info = getSeqLenAndKind(seq_obj) orelse return za_return_fallback(module);
    if (info.len == 0) return za_return_fallback(module);
    var best = extractExactF64(getSeqItem(seq_obj, info.is_list, 0)) orelse return za_return_fallback(module);
    if (is_max != 0) {
        for (1..info.len) |i| {
            const v = extractExactF64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
            if (v > best) best = v;
        }
    } else {
        for (1..info.len) |i| {
            const v = extractExactF64(getSeqItem(seq_obj, info.is_list, i)) orelse return za_return_fallback(module);
            if (v < best) best = v;
        }
    }
    return py.PyFloat_FromDouble(best);
}

export fn za_try_count_byte_exact(module: Object, data_obj: Object, needle_obj: Object, init_val: i64) Object {
    const needle = extractExactI64(needle_obj) orelse return za_return_fallback(module);
    return za_try_count_byte_i64(module, data_obj, needle, init_val);
}

export fn za_try_count_byte_i64(module: Object, data_obj: Object, needle: i64, init_val: i64) Object {
    var ptr: [*]const u8 = undefined;
    var len: usize = 0;
    var view: py.Py_buffer = undefined;
    if (za_get_readonly_buffer(data_obj, &ptr, &len, &view) != 0) {
        py.PyErr_Clear();
        return za_return_fallback(module);
    }
    defer za_release_buffer(&view);
    if (needle < 0 or needle > 255) {
        return py.PyLong_FromLongLong(init_val);
    }
    const cnt: u64 = simd.countByte(ptr[0..len], @intCast(needle));
    const acc: i128 = @as(i128, init_val) + @as(i128, @intCast(cnt));
    if (acc >= std.math.minInt(i64) and acc <= std.math.maxInt(i64)) {
        return py.PyLong_FromLongLong(@intCast(acc));
    }
    return za_return_fallback(module);
}

export fn za_deinit_pools() void {
    simd.deinitAllPools();
}
