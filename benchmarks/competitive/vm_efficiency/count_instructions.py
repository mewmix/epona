"""Build a disposable instruction-counting frontier VM or count one workload."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from workloads import ROOT, setup


def build(output):
    shutil.copytree(ROOT / 'native', output / 'native', dirs_exist_ok=True)
    shutil.copytree(ROOT / 'src', output / 'src', dirs_exist_ok=True)
    path = output / 'native' / 'ir_vm.zig'
    source = path.read_text()
    counters = '''
pub export var za_vm_profile_ops: [256]u64 = .{0} ** 256;
pub export var za_vm_profile_pairs: [65536]u64 = .{0} ** 65536;
pub export var za_vm_profile_io: [8]u64 = .{0} ** 8;

inline fn recordOpcode(op: u8, previous: *u16) u8 {
    za_vm_profile_ops[op] += 1;
    if (previous.* < 256) za_vm_profile_pairs[previous.* * 256 + @as(u16, op)] += 1;
    previous.* = op;
    return op;
}

'''
    source = source.replace('fn vmExecFrame(', counters + 'fn vmExecFrame(', 1)
    source = source.replace('    sw: switch (inst.op) {', '    var previous: u16 = 256;\n    sw: switch (recordOpcode(inst.op, &previous)) {', 1)
    source = source.replace('continue :sw inst.op;', 'continue :sw recordOpcode(inst.op, &previous);')
    extra = {
        '    switch (seq.kind) {': '    switch (seq.kind) {',
        '    guard_failed.* = 0;': '    za_vm_profile_io[0] += 1;\n    guard_failed.* = 0;',
        '            var dst: []u64 = undefined;': '            za_vm_profile_io[1] += n;\n            var dst: []u64 = undefined;',
        '    if (deopt_flag) {': '    if (deopt_flag) {\n        za_vm_profile_io[2] += 1;',
        '            const out_list = py.PyList_New(@intCast(items.len));': '            za_vm_profile_io[3] += items.len;\n            const out_list = py.PyList_New(@intCast(items.len));',
    }
    for before, after in extra.items():
        source = source.replace(before, after, 1)
    for kind in ('stream_list_i64', 'stream_list_f64', 'stream_tuple_i64', 'stream_tuple_f64'):
        before = f'        .{kind} => {{'
        source = source.replace(before, before + '\n            za_vm_profile_io[4] += 1;', 1)
    path.write_text(source)
    loader = ('import runpy,sysconfig; sysconfig.get_config_vars()["LDSHARED"]="gcc -shared"; '
              'runpy.run_path("native/build_native.py", run_name="__main__")')
    subprocess.run([sys.executable, '-c', loader], cwd=output, check=True)


def profile(case):
    import epona
    from epona import _epona_core

    binding = ctypes.CDLL(_epona_core.__file__)
    ops = (ctypes.c_uint64 * 256).in_dll(binding, 'za_vm_profile_ops')
    pairs = (ctypes.c_uint64 * 65536).in_dll(binding, 'za_vm_profile_pairs')
    io = (ctypes.c_uint64 * 8).in_dll(binding, 'za_vm_profile_io')
    names = {int(n): name for name, n in re.findall(r'^OP_(\w+) = (\d+)$',
                (ROOT / 'src' / 'epona' / 'tier3' / 'vm_compiler.py').read_text(), re.M)}
    fn, args, small, targets, _ = setup(case)
    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False,
                       hot_threshold=4, loop_threshold=2):
        for _ in range(2 if small is None else 5):
            fn(*(args if small is None else small))
        for buffer in (ops, pairs, io):
            ctypes.memset(buffer, 0, ctypes.sizeof(buffer))
        fn(*args)
        counts = {names[i]: count for i, count in enumerate(ops) if count}
        edges = {f'{names[i >> 8]} {names[i & 255]}': count for i, count in enumerate(pairs) if count}
        events = dict(zip(('vm_entries', 'dense_unboxed_elements', 'deopts', 'list_return_elements', 'stream_unboxed_elements'), io))
        hits = {target.__qualname__: epona.hook.code_stats(target.__code__)['hits'] for target in targets}
    return dict(instructions=sum(counts.values()), opcodes=counts, adjacent_pairs=edges, boundaries=events, target_hits=hits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path)
    parser.add_argument('--case')
    args = parser.parse_args()
    if args.build:
        build(args.build)
    elif args.case:
        print(json.dumps(profile(args.case)))
    else:
        parser.error('Choose a build directory or a workload')


if __name__ == '__main__':
    main()
