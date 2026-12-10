"""Offline snapshot and forwarding checks over the VM's word representation."""

from z3 import Array, BitVecSort, BitVecs, Function, Select, Solver, Store, sat, unsat


def check(expected, *constraints):
    solver = Solver()
    solver.add(*constraints)
    result = solver.check()
    assert result == expected, result
    return str(result)


def prove():
    cell = BitVecSort(8)
    word = BitVecSort(64)
    frame = Array('frame', cell, word)
    source, write, dst, scratch, other = BitVecs('source write dst scratch other', 8)
    value = Select(frame, source)
    replacement = Select(frame, other)
    after = Store(frame, write, replacement)
    snapshot_test = (value != Select(after, source),)

    op = Function('checked_op_success', word, word, word)
    result = op(value, replacement)
    separate = Store(frame, scratch, result)
    copied = Store(separate, dst, Select(separate, scratch))
    forwarded = Store(frame, dst, result)
    return {
        'no_interfering_slot_write': check(unsat, write != source, *snapshot_test),
        'overwritten_slot_can_change_snapshot': check(sat, write == source, *snapshot_test),
        'same_instruction_reads_before_writing': check(
            unsat, Select(copied, dst) != Select(forwarded, dst)),
    }


if __name__ == '__main__':
    import json

    print(json.dumps(prove(), indent=2))
