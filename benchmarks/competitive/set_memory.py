"""Measure traced allocation and process peak RSS away from timing samples."""

import argparse
import gc
import json
import os
import platform
import subprocess
import sys
import tracemalloc
from pathlib import Path

from bitset_algebra import overlap, stdlib_inputs


def peak_rss_bytes():
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == 'darwin' else peak * 1024


def worker(mode, profile):
    from epona.native_loader import core, hook

    rows, pairs = stdlib_inputs()
    original = sum(map(sys.getsizeof, rows))
    gc.collect()
    rss_before = peak_rss_bytes()
    if profile:
        tracemalloc.start()
    snapshot = None
    if mode == 'stock':
        result = overlap(rows, pairs)
    elif mode == 'dense':
        snapshot = hook._prepare_set_rows(rows, True)
        result = core._set_batch(snapshot, core._set_pairs(pairs, len(rows)))
    else:
        result = core._set_region(hook._set_provider(), rows, pairs, 0)
    rss_after = peak_rss_bytes()
    current, peak = tracemalloc.get_traced_memory() if profile else (None, None)
    tracemalloc.stop()
    result_bytes = sys.getsizeof(result)
    assert result == overlap(rows, pairs)
    payload = None
    if snapshot is not None:
        _, _, _, offsets, data = core._set_rows_layout(snapshot)
        payload = len(offsets) + len(data)
    return dict(mode=mode, profiled=profile, parity=True, original_set_tables_bytes=original,
                retained_result_list_bytes=result_bytes, retained_snapshot_payload_bytes=payload,
                additional_traced_current_bytes=current, additional_traced_peak_bytes=peak,
                process_peak_rss_before_bytes=rss_before, process_peak_rss_after_bytes=rss_after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--worker', choices=('stock', 'dense', 'adaptive'))
    parser.add_argument('--trace', action='store_true')
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.trace)))
        return
    samples = []
    for mode in ('stock', 'dense', 'adaptive'):
        for profile in (False, True):
            cmd = [sys.executable, __file__, '--worker', mode]
            if profile:
                cmd.append('--trace')
            observed = subprocess.check_output(cmd, text=True, env=dict(os.environ, PYTHONHASHSEED='1729'))
            samples.append(json.loads(observed))
    report = json.dumps(dict(machine=platform.machine(), python=sys.version, samples=samples), indent=2) + '\n'
    if args.output:
        args.output.write_text(report)
    print(report, end='')


if __name__ == '__main__':
    main()
