//! Bounded binary64 conversion shared by serialization consumers.
const std = @import("std");

fn digit(c: u8) bool {
    return c >= '0' and c <= '9';
}

fn decimalToken(text: []const u8) bool {
    if (text.len == 0 or text.len > 64) return false;
    var i: usize = @intFromBool(text[0] == '-');
    if (i == text.len or !digit(text[i])) return false;
    const first = text[i];
    i += 1;
    if (first != '0') {
        while (i < text.len and digit(text[i])) : (i += 1) {}
    }
    if (i < text.len and text[i] == '.') {
        i += 1;
        const start = i;
        while (i < text.len and digit(text[i])) : (i += 1) {}
        if (i == start) return false;
    }
    if (i < text.len and (text[i] == 'e' or text[i] == 'E')) {
        i += 1;
        if (i < text.len and (text[i] == '+' or text[i] == '-')) i += 1;
        const start = i;
        while (i < text.len and digit(text[i])) : (i += 1) {}
        if (i == start) return false;
    }
    return i == text.len;
}

/// The caller owns the floating-point environment guard and fallback.
pub export fn za_parse_decimal(ptr: [*]const u8, len: usize, result: *f64) c_int {
    const text = ptr[0..len];
    if (!decimalToken(text)) return 0;
    const parsed = std.fmt.parseFloat(f64, text) catch return 0;
    if (!std.math.isFinite(parsed)) return 0;
    result.* = parsed;
    return 1;
}

/// Emit CPython's finite binary64 repr into a caller-owned 32-byte buffer.
pub export fn za_format_decimal(value: f64, ptr: *[32]u8) usize {
    if (!std.math.isFinite(value)) return 0;
    var pos: usize = 0;
    if (std.math.signbit(value)) {
        ptr[0] = '-';
        pos = 1;
    }
    if (value == 0) {
        @memcpy(ptr[pos..][0..3], "0.0");
        return pos + 3;
    }

    var temporary: [std.fmt.format_float.min_buffer_size]u8 = undefined;
    const scientific = std.fmt.formatFloat(&temporary, @abs(value), .{}) catch return 0;
    const e = std.mem.indexOfScalar(u8, scientific, 'e') orelse return 0;
    const exponent = std.fmt.parseInt(i16, scientific[e + 1 ..], 10) catch return 0;
    if (exponent < -4 or exponent >= 16) {
        @memcpy(ptr[pos..][0 .. e + 1], scientific[0 .. e + 1]);
        pos += e + 1;
        ptr[pos] = if (exponent < 0) '-' else '+';
        pos += 1;
        const exp_digits = scientific[e + 1 + @intFromBool(exponent < 0) ..];
        if (exp_digits.len == 1) {
            ptr[pos] = '0';
            pos += 1;
        }
        @memcpy(ptr[pos..][0..exp_digits.len], exp_digits);
        return pos + exp_digits.len;
    }

    var digits: [17]u8 = undefined;
    digits[0] = scientific[0];
    const fraction = if (e > 1) scientific[2..e] else "";
    @memcpy(digits[1..][0..fraction.len], fraction);
    const digit_count = fraction.len + 1;
    if (exponent < 0) {
        @memcpy(ptr[pos..][0..2], "0.");
        pos += 2;
        const zeros: usize = @intCast(-exponent - 1);
        @memset(ptr[pos..][0..zeros], '0');
        pos += zeros;
        @memcpy(ptr[pos..][0..digit_count], digits[0..digit_count]);
        return pos + digit_count;
    }
    const point: usize = @intCast(exponent + 1);
    const whole = @min(point, digit_count);
    @memcpy(ptr[pos..][0..whole], digits[0..whole]);
    @memset(ptr[pos + whole ..][0 .. point - whole], '0');
    pos += point;
    ptr[pos] = '.';
    pos += 1;
    if (whole == digit_count) {
        ptr[pos] = '0';
        return pos + 1;
    }
    @memcpy(ptr[pos..][0 .. digit_count - whole], digits[whole..digit_count]);
    return pos + digit_count - whole;
}
