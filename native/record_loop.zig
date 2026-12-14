//! Private scalar registers for one complete, guarded record loop. The hook
//! owns all Python storage. No callback, ownership transfer or reassociation.
const std = @import("std");
const Value = extern struct {
    bits: u64,
    integer: u64,

    fn number(self: Value) f64 {
        return if (self.integer != 0) @floatFromInt(@as(i64, @bitCast(self.bits))) else @bitCast(self.bits);
    }
};

const Instruction = extern struct { op: u8, dst: u8, lhs: u8, rhs: u8 };

fn binary(op: u8, x: Value, y: Value) ?Value {
    @setFloatMode(.strict);
    if (x.integer != 0 and y.integer != 0) {
        const a: i64 = @bitCast(x.bits);
        const b: i64 = @bitCast(y.bits);
        const result = switch (op) {
            0 => @addWithOverflow(a, b),
            1 => @subWithOverflow(a, b),
            2 => @mulWithOverflow(a, b),
            else => return null, // CPython long true division rounds the ratio.
        };
        if (result[1] != 0) return null;
        return .{ .bits = @bitCast(result[0]), .integer = 1 };
    }
    const a = x.number();
    const b = y.number();
    const n = switch (op) {
        0 => a + b,
        1 => a - b,
        2 => a * b,
        3 => if (b != 0) a / b else return null,
        else => return null,
    };
    return .{ .bits = @bitCast(n), .integer = 0 };
}

// Instructions and all indices are validated by the hook before attachment.
// 4/5 branch on numeric truth, 6 copies into a loop-carried scalar.
pub export fn za_record_step(regs: *[32]Value, program: [*]const Instruction, count: usize) callconv(.c) c_int {
    var pc: usize = 0;
    while (pc < count) {
        const i = program[pc];
        pc += 1;
        const a = regs[i.lhs];
        switch (i.op) {
            4, 5 => if ((a.number() != 0) == (i.op == 5)) {
                pc = i.dst;
            },
            6 => regs[i.dst] = a,
            7, 8 => if ((a.number() != 0) == (i.op == 8)) return 2,
            else => regs[i.dst] = binary(i.op, a, regs[i.rhs]) orelse return 0,
        }
    }
    return 1;
}

test "ordered mixed arithmetic, overflow and deoptimization" {
    const one = Value{ .bits = 1, .integer = 1 };
    const zero = Value{ .bits = @bitCast(@as(f64, -0.0)), .integer = 0 };
    try std.testing.expect(binary(3, one, zero) == null);
    try std.testing.expectEqual(zero.bits, binary(2, one, zero).?.bits);
    try std.testing.expect(binary(0, one, .{ .bits = std.math.maxInt(i64), .integer = 1 }) == null);
}
