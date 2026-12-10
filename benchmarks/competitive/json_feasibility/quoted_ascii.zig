//! Benchmark-only ASCII span check patterned on Epona's 16-byte text kernel.
export fn za_json_unescaped_ascii(data: [*]const u8, len: usize) callconv(.C) bool {
    const V = @Vector(16, u8);
    var i: usize = 0;
    while (len - i >= 16) : (i += 16) {
        const bytes: V = data[i..][0..16].*;
        const control: u16 = @bitCast(bytes < @as(V, @splat(' ')));
        const high: u16 = @bitCast(bytes > @as(V, @splat('~')));
        const quote: u16 = @bitCast(bytes == @as(V, @splat('"')));
        const slash: u16 = @bitCast(bytes == @as(V, @splat('\\')));
        if (control | high | quote | slash != 0) return false;
    }
    while (i < len) : (i += 1) {
        const byte = data[i];
        if (byte < ' ' or byte > '~' or byte == '"' or byte == '\\') return false;
    }
    return true;
}
