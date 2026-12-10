"""Paired fresh-process benchmark for all 7 unmodified Ethereum ecosystem workloads (compiler-free)."""

from __future__ import annotations

import gc
import json
import math
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ethereum_workloads import ETHEREUM_WORKLOADS, setup

RESULTS_PATH = Path(__file__).resolve().parent / "results" / "p4-ethereum-speedup.json"

ITERS = {
    "ethereum-ape-calldata": 200,
    "ethereum-web3-codec": 200,
    "ethereum-eth-abi": 200,
    "ethereum-rlp": 200,
    "ethereum-checksum": 200,
    "ethereum-keccak": 200,
    "ethereum-sign-recover": 40,
}


def _worker(workload: str, mode: str, iters: int) -> dict:
    if mode == "epona":
        sys.path.insert(0, str(ROOT / "src"))
        import epona
        rt = epona.install(enable_zig_jit=False, enable_tier1=True, enable_tier2=True, enable_tier3=True)
    else:
        rt = None

    fn, args = setup(workload)
    ref = fn(*args)
    gc.collect()
    t0 = time.perf_counter_ns()
    res = None
    for _ in range(iters):
        res = fn(*args)
    dt_ms = (time.perf_counter_ns() - t0) / 1e6
    assert res == ref
    st = rt.stats() if rt is not None else None
    if rt is not None:
        rt.uninstall()

    if isinstance(res, dict):
        types = [type(x).__name__ for x in res.values()]
    elif isinstance(res, tuple):
        types = [type(x).__name__ for x in res]
    else:
        types = [type(res).__name__]

    return {
        "ms": dt_ms,
        "repr": repr(res)[:160],
        "types": types,
        "t1_hits": st["tier1"]["hits"] if st else 0,
        "t1_fb": st["tier1"]["fallbacks"] if st else 0,
        "t1_by": st["tier1"]["by_kernel_hits"] if st else {},
        "t3_hits": st["tier3"]["native_hits"] if st else 0,
        "t3_trig": st["tier3"]["compile_triggers"] if st else 0,
    }


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker":
        print(json.dumps(_worker(sys.argv[2], sys.argv[3], int(sys.argv[4]))))
        return

    rounds = 9
    results: dict[str, dict] = {}
    print(f"=== Paired Fresh-Process Ethereum Benchmark ({rounds} rounds, compiler-free) ===")
    for w in ETHEREUM_WORKLOADS:
        it = ITERS[w]
        s_ms, e_ms = [], []
        last_e = None
        for r in range(rounds):
            order = ("stock", "epona") if r % 2 == 0 else ("epona", "stock")
            pair = {}
            for m in order:
                p = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--worker", w, m, str(it)],
                    capture_output=True, text=True, check=True,
                )
                pair[m] = json.loads(p.stdout.strip().splitlines()[-1])
            assert pair["stock"]["repr"] == pair["epona"]["repr"], (w, pair)
            assert pair["stock"]["types"] == pair["epona"]["types"], (w, pair)
            s_ms.append(pair["stock"]["ms"])
            e_ms.append(pair["epona"]["ms"])
            last_e = pair["epona"]
        sm = statistics.median(s_ms)
        em = statistics.median(e_ms)
        sp = sm / em
        results[w] = {
            "iters": it,
            "stock_ms": round(sm, 4),
            "epona_ms": round(em, 4),
            "speedup": round(sp, 2),
            "t1_hits": last_e["t1_hits"],
            "t1_fb": last_e["t1_fb"],
            "t1_by": last_e["t1_by"],
            "t3_trig": last_e["t3_trig"],
            "stock_samples_ms": [round(x, 4) for x in s_ms],
            "epona_samples_ms": [round(x, 4) for x in e_ms],
        }
        print(
            f"  {w:24s} ({it:3d}x): stock={sm:7.3f} ms  epona={em:7.3f} ms  "
            f"speedup={sp:6.2f}x  t1_hits={last_e['t1_hits']:4d}  fb={last_e['t1_fb']}  "
            f"kernels={last_e['t1_by']}"
        )

    gmean = math.exp(sum(math.log(v["speedup"]) for v in results.values()) / len(results))
    print(f"\nGeometric mean speedup across all 7 Ethereum workloads: {gmean:.2f}x")
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps({
        "python": sys.version,
        "rounds": rounds,
        "gmean_speedup": round(gmean, 3),
        "workloads": results,
    }, indent=2) + "\n")
    print(f"Saved results to {RESULTS_PATH}")


if __name__ == "__main__":
    main()
