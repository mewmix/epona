//! Pure-Zig unboxed CSR graph algorithm kernels for NetworkX acceleration.
//!
//! Covers:
//! 1. Brandes unweighted betweenness centrality (all-pairs and k-sampled, directed/undirected,
//!    endpoints=True/False, normalized=True/False) with exact NetworkX 3.x rescaling.
//! 2. Oriented-DAG triangle counting (exact match to `nx.triangles(G)`).
//! 3. Binary-heap weighted Dijkstra shortest path lengths (exact match to
//!    `nx.single_source_dijkstra_path_length`).

const std = @import("std");
const set_algebra = @import("set_algebra.zig");

/// Count descendants of every vertex of a directed acyclic CSR graph.
/// Cycles, including self-loops, return 1 and leave dispatch to the caller.
pub export fn za_graph_dag_descendant_counts(n: u32, offsets: [*]const u32, neighbors: [*]const u32, out: [*]u32) c_int {
    if (n == 0) return 0;
    if (n > 4096) return 1;
    const allocator = std.heap.c_allocator;
    const indegree = allocator.alloc(u32, n) catch return -1;
    defer allocator.free(indegree);
    @memset(indegree, 0);
    for (neighbors[0..offsets[n]]) |node| indegree[node] += 1;
    const order = allocator.alloc(u32, n) catch return -1;
    defer allocator.free(order);
    var end: usize = 0;
    for (indegree, 0..) |degree, node| {
        if (degree == 0) {
            order[end] = @intCast(node);
            end += 1;
        }
    }
    var head: usize = 0;
    while (head < end) : (head += 1) {
        const node = order[head];
        for (neighbors[offsets[node]..offsets[node + 1]]) |child| {
            indegree[child] -= 1;
            if (indegree[child] == 0) {
                order[end] = child;
                end += 1;
            }
        }
    }
    if (end != n) return 1;
    const words = (@as(usize, n) + 63) / 64;
    const reachable = allocator.alloc(u64, words * n) catch return -1;
    defer allocator.free(reachable);
    @memset(reachable, 0);
    while (end > 0) {
        end -= 1;
        const node = order[end];
        const row = reachable[@as(usize, node) * words ..][0..words];
        for (neighbors[offsets[node]..offsets[node + 1]]) |child| {
            set_algebra.unionInto(row, reachable[@as(usize, child) * words ..][0..words]);
            row[child / 64] |= @as(u64, 1) << @as(u6, @truncate(child));
        }
        out[node] = @intCast(set_algebra.cardinality(row));
    }
    return 0;
}

/// Brandes unweighted betweenness centrality over CSR adjacency.
/// Returns 0 on success, -1 on allocation failure.
pub export fn za_graph_betweenness_unweighted(
    n_u32: u32,
    offsets: [*]const u32,
    neighbors: [*]const u32,
    sources: [*]const u32,
    nsources_u32: u32,
    is_sampled: u8,
    directed: u8,
    normalized: u8,
    endpoints: u8,
    out_bc: [*]f64,
) callconv(.C) c_int {
    const n: usize = n_u32;
    const nsources: usize = nsources_u32;
    const m: usize = offsets[n];
    @memset(out_bc[0..n], 0.0);
    if (n == 0 or nsources == 0) return 0;

    const alloc = std.heap.c_allocator;
    const stack = alloc.alloc(u32, n) catch return -1;
    defer alloc.free(stack);
    const queue = alloc.alloc(u32, n) catch return -1;
    defer alloc.free(queue);
    const dist = alloc.alloc(i32, n) catch return -1;
    defer alloc.free(dist);
    const sigma = alloc.alloc(f64, n) catch return -1;
    defer alloc.free(sigma);
    const delta = alloc.alloc(f64, n) catch return -1;
    defer alloc.free(delta);
    const pred_head = alloc.alloc(i32, n) catch return -1;
    defer alloc.free(pred_head);
    const pred_cap: usize = if (m > 0) m else 1;
    const pred_node = alloc.alloc(u32, pred_cap) catch return -1;
    defer alloc.free(pred_node);
    const pred_next = alloc.alloc(i32, pred_cap) catch return -1;
    defer alloc.free(pred_next);

    var si: usize = 0;
    while (si < nsources) : (si += 1) {
        const s: u32 = sources[si];
        if (s >= n_u32) continue;

        @memset(dist, -1);
        @memset(sigma, 0.0);
        @memset(delta, 0.0);
        @memset(pred_head, -1);

        var stack_len: usize = 0;
        var q_head: usize = 0;
        var q_tail: usize = 0;
        var pred_used: usize = 0;

        dist[s] = 0;
        sigma[s] = 1.0;
        queue[q_tail] = s;
        q_tail += 1;

        while (q_head < q_tail) {
            const v = queue[q_head];
            q_head += 1;
            stack[stack_len] = v;
            stack_len += 1;
            const dv = dist[v];
            const sv = sigma[v];
            const start = offsets[v];
            const end = offsets[v + 1];
            var ei: u32 = start;
            while (ei < end) : (ei += 1) {
                const w = neighbors[ei];
                const dw = dist[w];
                if (dw < 0) {
                    dist[w] = dv + 1;
                    queue[q_tail] = w;
                    q_tail += 1;
                    sigma[w] += sv;
                    pred_node[pred_used] = v;
                    pred_next[pred_used] = pred_head[w];
                    pred_head[w] = @intCast(pred_used);
                    pred_used += 1;
                } else if (dw == dv + 1) {
                    sigma[w] += sv;
                    pred_node[pred_used] = v;
                    pred_next[pred_used] = pred_head[w];
                    pred_head[w] = @intCast(pred_used);
                    pred_used += 1;
                }
            }
        }

        if (endpoints != 0) {
            out_bc[s] += @floatFromInt(stack_len - 1);
            var idx = stack_len;
            while (idx > 0) {
                idx -= 1;
                const w = stack[idx];
                const coeff = (1.0 + delta[w]) / sigma[w];
                var p = pred_head[w];
                while (p >= 0) {
                    const pu: usize = @intCast(p);
                    const v = pred_node[pu];
                    delta[v] += sigma[v] * coeff;
                    p = pred_next[pu];
                }
                if (w != s) {
                    out_bc[w] += delta[w] + 1.0;
                }
            }
        } else {
            var idx = stack_len;
            while (idx > 0) {
                idx -= 1;
                const w = stack[idx];
                const coeff = (1.0 + delta[w]) / sigma[w];
                var p = pred_head[w];
                while (p >= 0) {
                    const pu: usize = @intCast(p);
                    const v = pred_node[pu];
                    delta[v] += sigma[v] * coeff;
                    p = pred_next[pu];
                }
                if (w != s) {
                    out_bc[w] += delta[w];
                }
            }
        }
    }

    // Exact NetworkX 3.x `_rescale`
    const N: usize = if (endpoints != 0) n else (if (n > 0) n - 1 else 0);
    if (N < 2) return 0;

    const K_source: f64 = if (is_sampled != 0) @floatFromInt(nsources) else @floatFromInt(N);
    const Nf: f64 = @floatFromInt(N);

    if (is_sampled == 0 or endpoints != 0) {
        var scale: f64 = 1.0;
        if (normalized != 0) {
            scale = 1.0 / (K_source * (Nf - 1.0));
        } else {
            const correction: f64 = if (directed != 0) 1.0 else 2.0;
            scale = Nf / (K_source * correction);
        }
        if (scale != 1.0) {
            for (0..n) |v| out_bc[v] *= scale;
        }
    } else {
        const scale_source: f64 = if (normalized != 0)
            (if (nsources > 1) 1.0 / ((K_source - 1.0) * (Nf - 1.0)) else std.math.nan(f64))
        else blk: {
            const corr: f64 = if (directed != 0) 1.0 else 2.0;
            break :blk if (nsources > 1) Nf / ((K_source - 1.0) * corr) else std.math.nan(f64);
        };
        const scale_nonsource: f64 = if (normalized != 0)
            1.0 / (K_source * (Nf - 1.0))
        else blk: {
            const corr: f64 = if (directed != 0) 1.0 else 2.0;
            break :blk Nf / (K_source * corr);
        };

        const is_src = alloc.alloc(u8, n) catch return -1;
        defer alloc.free(is_src);
        @memset(is_src, 0);
        for (0..nsources) |i| {
            if (sources[i] < n_u32) is_src[sources[i]] = 1;
        }
        for (0..n) |v| {
            out_bc[v] *= if (is_src[v] != 0) scale_source else scale_nonsource;
        }
    }
    return 0;
}

/// Exact undirected triangle counts per node (ignores self-loops, matches `nx.triangles(G)`).
/// Returns 0 on success, -1 on allocation failure.
pub export fn za_graph_triangles(
    n_u32: u32,
    offsets: [*]const u32,
    neighbors: [*]const u32,
    out_tri: [*]u64,
) callconv(.C) c_int {
    const n: usize = n_u32;
    @memset(out_tri[0..n], 0);
    if (n < 3) return 0;

    const alloc = std.heap.c_allocator;
    const fwd_off = alloc.alloc(u32, n + 1) catch return -1;
    defer alloc.free(fwd_off);

    // Count forward edges (w > u) per node (ignoring self-loops w == u)
    var total_fwd: u32 = 0;
    for (0..n) |u| {
        fwd_off[u] = total_fwd;
        const start = offsets[u];
        const end = offsets[u + 1];
        var ei = start;
        while (ei < end) : (ei += 1) {
            if (neighbors[ei] > @as(u32, @intCast(u))) {
                total_fwd += 1;
            }
        }
    }
    fwd_off[n] = total_fwd;
    if (total_fwd == 0) return 0;

    const fwd_nbrs = alloc.alloc(u32, total_fwd) catch return -1;
    defer alloc.free(fwd_nbrs);

    // Fill and sort each node's forward neighbor list
    for (0..n) |u| {
        var pos = fwd_off[u];
        const start = offsets[u];
        const end = offsets[u + 1];
        var ei = start;
        while (ei < end) : (ei += 1) {
            const w = neighbors[ei];
            if (w > @as(u32, @intCast(u))) {
                fwd_nbrs[pos] = w;
                pos += 1;
            }
        }
        const slice = fwd_nbrs[fwd_off[u]..pos];
        if (slice.len > 1) {
            std.mem.sortUnstable(u32, slice, {}, std.sort.asc(u32));
        }
    }

    // Two-pointer sorted intersection for each forward edge (u, v)
    for (0..n) |u| {
        const u_start = fwd_off[u];
        const u_end = fwd_off[u + 1];
        var ui = u_start;
        while (ui < u_end) : (ui += 1) {
            const v = fwd_nbrs[ui];
            const v_start = fwd_off[v];
            const v_end = fwd_off[v + 1];
            if (v_start == v_end) continue;

            var p1 = ui + 1; // only w > v can match since both lists are sorted & > u, > v
            var p2 = v_start;
            var count: u64 = 0;
            while (p1 < u_end and p2 < v_end) {
                const a = fwd_nbrs[p1];
                const b = fwd_nbrs[p2];
                if (a == b) {
                    count += 1;
                    out_tri[a] += 1;
                    p1 += 1;
                    p2 += 1;
                } else if (a < b) {
                    p1 += 1;
                } else {
                    p2 += 1;
                }
            }
            if (count > 0) {
                out_tri[u] += count;
                out_tri[v] += count;
            }
        }
    }
    return 0;
}

const HeapItem = struct {
    dist: f64,
    node: u32,
};

fn heapPush(heap: *std.ArrayListUnmanaged(HeapItem), alloc: std.mem.Allocator, item: HeapItem) !void {
    try heap.append(alloc, item);
    var i = heap.items.len - 1;
    while (i > 0) {
        const p = (i - 1) >> 1;
        if (heap.items[p].dist <= heap.items[i].dist) break;
        const tmp = heap.items[p];
        heap.items[p] = heap.items[i];
        heap.items[i] = tmp;
        i = p;
    }
}

fn heapPop(heap: *std.ArrayListUnmanaged(HeapItem)) HeapItem {
    const top = heap.items[0];
    const last = heap.pop().?;
    if (heap.items.len > 0) {
        heap.items[0] = last;
        var i: usize = 0;
        const len = heap.items.len;
        while (true) {
            const l = (i << 1) + 1;
            if (l >= len) break;
            const r = l + 1;
            var smallest = l;
            if (r < len and heap.items[r].dist < heap.items[l].dist) {
                smallest = r;
            }
            if (heap.items[i].dist <= heap.items[smallest].dist) break;
            const tmp = heap.items[i];
            heap.items[i] = heap.items[smallest];
            heap.items[smallest] = tmp;
            i = smallest;
        }
    }
    return top;
}

/// Binary-heap weighted Dijkstra single-source shortest path lengths.
/// Returns 0 on success, -1 on allocation failure, -2 if exact int precision could exceed 2^52.
pub export fn za_graph_dijkstra_length(
    n_u32: u32,
    offsets: [*]const u32,
    neighbors: [*]const u32,
    weights: [*]const f64,
    source: u32,
    has_cutoff: u8,
    cutoff: f64,
    check_exact_int: u8,
    out_dist: [*]f64,
    out_reached: [*]u8,
) callconv(.C) c_int {
    const n: usize = n_u32;
    @memset(out_reached[0..n], 0);
    if (n == 0 or source >= n_u32) return 0;

    const alloc = std.heap.c_allocator;
    const seen = alloc.alloc(f64, n) catch return -1;
    defer alloc.free(seen);
    @memset(seen, std.math.inf(f64));

    var heap = std.ArrayListUnmanaged(HeapItem){};
    defer heap.deinit(alloc);

    seen[source] = 0.0;
    heapPush(&heap, alloc, .{ .dist = 0.0, .node = source }) catch return -1;

    while (heap.items.len > 0) {
        const cur = heapPop(&heap);
        const u = cur.node;
        if (out_reached[u] != 0) continue;
        out_reached[u] = 1;
        out_dist[u] = cur.dist;

        const start = offsets[u];
        const end = offsets[u + 1];
        var ei = start;
        while (ei < end) : (ei += 1) {
            const v = neighbors[ei];
            if (out_reached[v] != 0) continue;
            const w = weights[ei];
            const nd = cur.dist + w;
            if (check_exact_int != 0 and nd > 4503599627370496.0) { // 2^52
                return -2;
            }
            if (has_cutoff != 0 and nd > cutoff) continue;
            if (nd < seen[v]) {
                seen[v] = nd;
                heapPush(&heap, alloc, .{ .dist = nd, .node = v }) catch return -1;
            }
        }
    }
    return 0;
}

test "graph_kernels_triangle_and_betweenness_and_dijkstra" {
    // Undirected 4-node graph: 0-1, 1-2, 2-0 (triangle), 2-3 (tail)
    const offsets = [_]u32{ 0, 2, 4, 7, 8 };
    const nbrs = [_]u32{ 1, 2, 0, 2, 0, 1, 3, 2 };
    const weights = [_]f64{ 1.0, 4.0, 1.0, 2.0, 4.0, 2.0, 1.0, 1.0 };

    var tri: [4]u64 = undefined;
    try std.testing.expectEqual(@as(c_int, 0), za_graph_triangles(4, &offsets, &nbrs, &tri));
    try std.testing.expectEqualSlices(u64, &[_]u64{ 1, 1, 1, 0 }, &tri);

    const srcs = [_]u32{ 0, 1, 2, 3 };
    var bc: [4]f64 = undefined;
    try std.testing.expectEqual(@as(c_int, 0), za_graph_betweenness_unweighted(4, &offsets, &nbrs, &srcs, 4, 0, 0, 1, 0, &bc));
    // Only node 2 lies on shortest paths (0-2-3 and 1-2-3): normalized = 2 / ((4-1)*(4-2)/2) = 2/3
    try std.testing.expectApproxEqAbs(@as(f64, 0.0), bc[0], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 0.0), bc[1], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 2.0 / 3.0), bc[2], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 0.0), bc[3], 1e-12);

    var dist: [4]f64 = undefined;
    var reached: [4]u8 = undefined;
    try std.testing.expectEqual(@as(c_int, 0), za_graph_dijkstra_length(4, &offsets, &nbrs, &weights, 0, 0, 0.0, 1, &dist, &reached));
    try std.testing.expectEqualSlices(u8, &[_]u8{ 1, 1, 1, 1 }, &reached);
    try std.testing.expectApproxEqAbs(@as(f64, 0.0), dist[0], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 1.0), dist[1], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 3.0), dist[2], 1e-12);
    try std.testing.expectApproxEqAbs(@as(f64, 4.0), dist[3], 1e-12);
}
