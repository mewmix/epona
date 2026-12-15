"""Paired, fresh-process SafeTx hashing qualification. See README for setup."""
import argparse
import contextlib
import cProfile
import hashlib
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

N = 5000
ADDRESS = '0xFEB4acf3df3cDEA7399794D0869ef76A6EfAff52'

def worker(mode, profile=False):
    from eip712 import hash_message
    from eip712.common import create_safe_tx_def
    start = time.perf_counter_ns()
    if mode == 'epona':
        import epona
        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        ctx = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    else:
        ctx = contextlib.nullcontext(None)
    with ctx as runtime:
        install_ns = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        tx = create_safe_tx_def(version='1.3.0', contract_address=ADDRESS, chain_id=1)
        setup_ns = time.perf_counter_ns() - start
        # Identical deterministic inputs in each process. Construction is timed.
        def run():
            return [hash_message(tx(to=ADDRESS, nonce=i, value=i * 12345,
                                    data=i.to_bytes(4, 'big'))).hex() for i in range(N)]
        before = runtime.stats() if runtime else None
        profiler = cProfile.Profile() if profile else None
        if profiler: profiler.enable()
        start = time.perf_counter_ns()
        hashes = run()
        elapsed = time.perf_counter_ns() - start
        if profiler:
            profiler.disable()
            profiler.dump_stats('profile.pstats')
        after = runtime.stats() if runtime else None
    return dict(mode=mode, install_ns=install_ns, setup_ns=setup_ns, elapsed_ns=elapsed,
                hashes=hashes, before=before, after=after)

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--worker', choices=['stock','epona'])
    p.add_argument('--profile', action='store_true')
    p.add_argument('--output', default='results.json')
    a = p.parse_args()
    if a.worker:
        print(json.dumps(worker(a.worker, a.profile)))
        return
    rows = []
    expected = None
    rng = random.Random(712)
    for block in range(5):
        modes = ['stock', 'epona']; rng.shuffle(modes)
        for mode in modes:
            env = dict(os.environ, PYTHONHASHSEED='0')
            data = json.loads(subprocess.check_output([sys.executable, __file__, '--worker', mode], env=env))
            hashes = data.pop('hashes')
            assert len(hashes) == N and len(set(hashes)) == N
            if expected is None: expected = hashes
            assert hashes == expected, f'hash mismatch in block {block} {mode}'
            data['block'] = block
            data['hashes_sha256'] = hashlib.sha256(''.join(hashes).encode()).hexdigest()
            rows.append(data)
            print(f"block {block} {mode}: {data['elapsed_ns']/1e9:.3f}s", flush=True)
    stock = statistics.median(r['elapsed_ns'] for r in rows if r['mode']=='stock')
    active = statistics.median(r['elapsed_ns'] for r in rows if r['mode']=='epona')
    report = dict(python=sys.version, platform=platform.platform(), count=N, blocks=5,
                  parity='all 5000 hashes equal in all 10 processes', stock_median_ns=stock,
                  epona_median_ns=active, speedup=stock/active, samples=rows)
    Path(a.output).write_text(json.dumps(report, indent=2)+'\n')
if __name__ == '__main__': main()
