//! SIMD-accelerated HTML escaping kernels for `_epona_core.abi3.so`.
//!
//! Uses 16-byte SIMD vector scans over UTF-8 bytes (safe for all Unicode because
//! UTF-8 continuation/leading bytes are >= 0x80 and never collide with ASCII
//! `& < > " '`). Returns -1 when no escaping is needed (zero-copy fast path).

const std = @import("std");

/// Mode 0 = markupsafe (`"` -> `&#34;`, `'` -> `&#39;`)
/// Mode 1 = django / stdlib html.escape (`"` -> `&quot;`, `'` -> `&#x27;`)
pub export fn za_html_escape_measure(
    src: [*]const u8,
    len: usize,
    mode: u8,
) callconv(.C) isize {
    const V = @Vector(16, u8);
    const v_amp: V = @splat('&');
    const v_lt: V = @splat('<');
    const v_gt: V = @splat('>');
    const v_dq: V = @splat('"');
    const v_sq: V = @splat('\'');

    var i: usize = 0;
    var first_special: usize = len;

    // Fast SIMD scan to detect whether any character requires escaping at all.
    while (i + 16 <= len) : (i += 16) {
        const chunk: V = src[i..][0..16].*;
        const bits: u16 = @as(u16, @bitCast(chunk == v_amp)) |
            @as(u16, @bitCast(chunk == v_lt)) |
            @as(u16, @bitCast(chunk == v_gt)) |
            @as(u16, @bitCast(chunk == v_dq)) |
            @as(u16, @bitCast(chunk == v_sq));
        if (bits != 0) {
            first_special = i + @ctz(bits);
            break;
        }
    }
    if (first_special == len) {
        while (i < len) : (i += 1) {
            switch (src[i]) {
                '&', '<', '>', '"', '\'' => {
                    first_special = i;
                    break;
                },
                else => {},
            }
        }
    }
    if (first_special == len) {
        return -1; // Zero special characters: caller can reuse original string directly
    }

    // Compute exact escaped byte length starting from first_special
    var extra: usize = 0;
    const dq_extra: usize = if (mode == 0) 4 else 5; // "&#34;" (+4) vs "&quot;" (+5)
    const sq_add: usize = if (mode == 0) 4 else 5; // "&#39;" (+4) vs "&#x27;" (+5)

    var j: usize = first_special;
    while (j < len) : (j += 1) {
        switch (src[j]) {
            '&' => extra += 4, // &amp;
            '<' => extra += 3, // &lt;
            '>' => extra += 3, // &gt;
            '"' => extra += dq_extra,
            '\'' => extra += sq_add,
            else => {},
        }
    }
    return @intCast(len + extra);
}

pub export fn za_html_escape_write(
    src: [*]const u8,
    len: usize,
    mode: u8,
    dst: [*]u8,
) callconv(.C) usize {
    const dq_str: []const u8 = if (mode == 0) "&#34;" else "&quot;";
    const sq_str: []const u8 = if (mode == 0) "&#39;" else "&#x27;";

    const V = @Vector(16, u8);
    const v_amp: V = @splat('&');
    const v_lt: V = @splat('<');
    const v_gt: V = @splat('>');
    const v_dq: V = @splat('"');
    const v_sq: V = @splat('\'');

    var i: usize = 0;
    var o: usize = 0;

    while (i + 16 <= len) {
        const chunk: V = src[i..][0..16].*;
        const bits: u16 = @as(u16, @bitCast(chunk == v_amp)) |
            @as(u16, @bitCast(chunk == v_lt)) |
            @as(u16, @bitCast(chunk == v_gt)) |
            @as(u16, @bitCast(chunk == v_dq)) |
            @as(u16, @bitCast(chunk == v_sq));
        if (bits == 0) {
            @memcpy(dst[o .. o + 16], src[i .. i + 16]);
            i += 16;
            o += 16;
            continue;
        }
        const lead: usize = @ctz(bits);
        if (lead > 0) {
            @memcpy(dst[o .. o + lead], src[i .. i + lead]);
            i += lead;
            o += lead;
        }
        switch (src[i]) {
            '&' => {
                @memcpy(dst[o .. o + 5], "&amp;");
                o += 5;
            },
            '<' => {
                @memcpy(dst[o .. o + 4], "&lt;");
                o += 4;
            },
            '>' => {
                @memcpy(dst[o .. o + 4], "&gt;");
                o += 4;
            },
            '"' => {
                @memcpy(dst[o .. o + dq_str.len], dq_str);
                o += dq_str.len;
            },
            '\'' => {
                @memcpy(dst[o .. o + sq_str.len], sq_str);
                o += sq_str.len;
            },
            else => {
                dst[o] = src[i];
                o += 1;
            },
        }
        i += 1;
    }

    while (i < len) : (i += 1) {
        switch (src[i]) {
            '&' => {
                @memcpy(dst[o .. o + 5], "&amp;");
                o += 5;
            },
            '<' => {
                @memcpy(dst[o .. o + 4], "&lt;");
                o += 4;
            },
            '>' => {
                @memcpy(dst[o .. o + 4], "&gt;");
                o += 4;
            },
            '"' => {
                @memcpy(dst[o .. o + dq_str.len], dq_str);
                o += dq_str.len;
            },
            '\'' => {
                @memcpy(dst[o .. o + sq_str.len], sq_str);
                o += sq_str.len;
            },
            else => {
                dst[o] = src[i];
                o += 1;
            },
        }
    }
    return o;
}

test "html_escape_modes" {
    const s = "hello <world> & \"quotes\" 'single'";
    const m0 = za_html_escape_measure(s.ptr, s.len, 0);
    try std.testing.expect(m0 > 0);
    var buf: [128]u8 = undefined;
    const w0 = za_html_escape_write(s.ptr, s.len, 0, &buf);
    try std.testing.expectEqual(@as(usize, @intCast(m0)), w0);
    try std.testing.expectEqualStrings("hello &lt;world&gt; &amp; &#34;quotes&#34; &#39;single&#39;", buf[0..w0]);

    const m1 = za_html_escape_measure(s.ptr, s.len, 1);
    const w1 = za_html_escape_write(s.ptr, s.len, 1, &buf);
    try std.testing.expectEqual(@as(usize, @intCast(m1)), w1);
    try std.testing.expectEqualStrings("hello &lt;world&gt; &amp; &quot;quotes&quot; &#x27;single&#x27;", buf[0..w1]);

    const plain = "plain_ascii_string_1234567890_abcdef";
    try std.testing.expectEqual(@as(isize, -1), za_html_escape_measure(plain.ptr, plain.len, 0));
}
