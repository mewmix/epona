// Appended to the existing VM by build_prepared.py in a disposable checkout.
pub export fn za_vm_prepared_map(
    prog: *const VmProgram,
    source: Object,
    reuse: c_int,
) callconv(.C) Object {
    if (prog.nparams != 1 or prog.ret_kind != TY_F64 or prog.nfresh != 0 or
        prog.is_recursive != 0 or prog.stream_inputs != 0) return null;
    const kind: u8 = switch (prog.param_kinds[0]) {
        TY_TUPLE2_I64_LIST_I64 => TY_LIST_I64,
        TY_TUPLE2_I64_LIST_F64 => TY_LIST_F64,
        TY_TUPLE2_I64_TUPLE_F64 => TY_TUPLE_F64,
        else => return null,
    };
    const is_list = kind != TY_TUPLE_F64;
    if ((if (is_list) k.za_is_list_exact(source) else k.za_is_tuple_exact(source)) == 0) return null;
    const size = if (is_list) py.PyList_Size(source) else py.PyTuple_Size(source);
    if (size <= 0 or size > 4096) return null;
    const count: usize = @intCast(size);
    const alloc = std.heap.c_allocator;
    var small: [512]u64 = undefined;
    var seqs: [MAX_SEQS]SeqBuf = @splat(SeqBuf{});
    defer if (seqs[0].heap_u64) |heap| alloc.free(heap);
    if (!unboxSeq(source, kind, false, &small, alloc, &seqs[0])) return null;

    const params: [8]u64 = @splat(0);
    const seq_handles: [8]u64 = @splat(0);
    var index: [8]u64 = @splat(0);
    var fresh: [MAX_FRESH]std.ArrayListUnmanaged(u64) = @splat(.{});
    var output: [4096]u64 = undefined;
    for (output[0..count], 0..) |*value, i| {
        if (reuse == 0 and i != 0) {
            if (seqs[0].heap_u64) |heap| alloc.free(heap);
            seqs[0] = .{};
            if (!unboxSeq(source, kind, false, &small, alloc, &seqs[0])) return null;
        }
        index[0] = i;
        var failed = false;
        value.* = if (prog.nregs <= 32 and prog.nslots <= 16)
            vmExecFrame(32, 16, prog, &params, &index, &seq_handles, &seqs, &fresh, alloc, 0, &failed, null)
        else
            vmExecFrame(MAX_REGS, MAX_SLOTS, prog, &params, &index, &seq_handles, &seqs, &fresh, alloc, 0, &failed, null);
        if (failed) return null;
    }
    // No Python allocation or callback during the batch. In particular no
    // snapshot survives boxing, Python execution, or a subsequent invocation.
    const result = py.PyList_New(size);
    if (result == null) return null;
    for (output[0..count], 0..) |value, i| {
        const item = py.PyFloat_FromDouble(asF64(value));
        if (item == null) {
            py.Py_DecRef(result);
            return null;
        }
        k.za_list_set_steal(result, @intCast(i), item);
    }
    return result;
}
