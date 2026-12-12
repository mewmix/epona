// Independent manual reference for the signed-byte fixture domain ONLY.
// The caller checks inputs. Whole results fit i64 for the fixture sizes.
const Bin = struct {
    mass: i64 = 0,
    sum: i64 = 0,
    square: i64 = 0,

    fn add(self: *Bin, x: i64, w: i64) void {
        self.mass += w;
        self.sum += x * w;
        self.square += x * x * w;
    }
    fn merge(self: *Bin, b: Bin) void {
        self.mass += b.mass;
        self.sum += b.sum;
        self.square += b.square;
    }
    fn errorAt(self: Bin, q: i64) i64 {
        return self.square - 2 * q * self.sum + self.mass * q * q;
    }
};

fn idx(x: i64) usize {
    return @intCast(x + 129);
}

// Columns are v, w, q, r. For overlap the min and max define the endpoints.
export fn reference(op: u32, x: [*]const i64, w: [*]const i64, n: usize, q: [*]const i64, r: [*]const i64, m: usize, out: [*]i64) void {
    var bins = [_]Bin{.{}} ** 257;
    var ends = [_]i64{0} ** 257;
    var first = Bin{};
    var second = Bin{};
    var scalar: i64 = 0;
    for (0..n) |i| {
        const v = x[i];
        const y = w[i];
        switch (op) {
            6 => first.add(v, y),
            8, 9 => {
                first.add(v, 1);
                second.add(y, 1);
            },
            11 => {
                var j = idx(v);
                scalar += @intCast(i);
                while (j > 0) : (j &= j - 1) scalar -= ends[j];
                j = idx(v);
                while (j <= 256) : (j += j & (0 -% j)) ends[j] += 1;
            },
            12, 13 => {
                const weight = if (op == 13) y else 1;
                bins[idx(@min(v, y))].mass += weight;
                ends[idx(@max(v, y))] += weight;
            },
            14, 15, 16 => bins[idx(v)].add(y, 1),
            else => bins[idx(v)].add(v, if (op == 7) y else 1),
        }
    }
    if (op < 14 and op != 11) {
        for (1..257) |j| {
            if (op == 10) scalar += bins[j].mass * ((@as(i64, @intCast(j)) - 129) * bins[j - 1].mass - bins[j - 1].sum);
            bins[j].merge(bins[j - 1]);
            ends[j] += ends[j - 1];
        }
    }
    const all = bins[256];
    for (0..m) |i| {
        const a = q[i];
        const b = r[i];
        const l = bins[idx(a)];
        const before = bins[idx(a) - 1];
        switch (op) {
            10, 11 => break,
            15, 16 => scalar += @intFromBool((l.mass > 0) == (op == 15)),
            else => out[i] = switch (op) {
                0, 7 => a * (2 * l.mass - all.mass) + all.sum - 2 * l.sum,
                1 => all.errorAt(a) - l.errorAt(a),
                2 => l.sum + a * (all.mass - l.mass),
                3 => blk: {
                    const lo = bins[idx(@max(-129, a - 3))];
                    const hi = bins[idx(@min(127, a + 7))];
                    break :blk -3 * lo.mass + hi.sum - lo.sum - a * (hi.mass - lo.mass) + 7 * (all.mass - hi.mass);
                },
                4 => l.square + a * (all.mass - l.mass),
                5 => before.square,
                6 => first.errorAt(a),
                8 => first.errorAt(a) + second.errorAt(b),
                9 => first.sum * a + second.sum * b,
                12, 13 => bins[idx(@max(a, b))].mass - ends[idx(@min(a, b)) - 1],
                14 => l.errorAt(b),
                else => unreachable,
            },
        }
    }
    if (op == 10 or op == 11 or op >= 15) out[0] = scalar;
}
