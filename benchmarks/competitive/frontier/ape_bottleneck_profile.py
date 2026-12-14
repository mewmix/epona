"""Profile Ape plugin initialization, trace conversion, and nested ABI operations.

Strictly separates stock CPU attribution (`cProfile(time.process_time)`) from
Epona timing and admission diagnostics.
"""

from __future__ import annotations

import cProfile
import json
import os
import pstats
import sys
import time


def _top_exclusive(prof: cProfile.Profile, limit: int = 15) -> tuple[float, list[dict]]:
    stats = pstats.Stats(prof)
    total = stats.total_tt or 1e-9
    rows = []
    for (fn, line, name), (_, nc, tt, ct, _) in stats.stats.items():
        short = fn.split("site-packages/")[-1]
        rows.append({
            "file": short,
            "line": line,
            "name": name,
            "calls": nc,
            "own_s": tt,
            "own_pct": 100.0 * tt / total,
            "cum_s": ct,
        })
    rows.sort(key=lambda r: -r["own_s"])
    return total, rows[:limit]


def profile_plugin_init(use_epona: bool):
    rt = None
    if use_epona:
        import epona
        rt = epona.install(enable_zig_jit=False)
    prof = cProfile.Profile(time.process_time)
    t0 = time.perf_counter()
    prof.enable()
    import ape
    from ape.plugins import pluggy_manager
    _ = pluggy_manager.get_plugins()
    _ = ape.networks.ecosystem_names
    _ = ape.compilers.registered_compilers
    prof.disable()
    wall_ms = (time.perf_counter() - t0) * 1000.0
    total, top = _top_exclusive(prof, 15)
    st = rt.stats() if rt is not None else {}
    if st and "tier3" in st:
        st["tier3"].pop("functions", None)
    return {"case": "ape_plugin_init", "epona": use_epona, "wall_ms": wall_ms, "cpu_s": total, "top": top, "stats": st}


def _make_synthetic_geth_trace(n_frames: int = 4000):
    """Build deterministic realistic EVM TraceFrame dicts matching Anvil's 18k-frame schema."""
    from evm_trace import TraceFrame
    frames = []
    # Simulate nested CALL / SLOAD / SSTORE / ADD / PUSH / RETURN frames
    depth = 1
    gas = 500_000
    for i in range(n_frames):
        rem = i % 40
        if rem == 5 and depth < 4:
            op = "CALL"
            stack = [hex(0x20), hex(0x0), hex(0x44), hex(0x0), hex(0x0), hex(0x1111111111111111111111111111111111111111), hex(gas - 5000)]
            mem = ["00" * 32, "a9059cbb" + "00" * 28]
            frames.append(TraceFrame(pc=i * 2, op=op, gas=gas, gasCost=700, depth=depth, stack=stack, memory=mem))
            depth += 1
        elif rem == 35 and depth > 1:
            op = "RETURN"
            stack = [hex(0x20), hex(0x0)]
            mem = ["00" * 31 + "01"]
            frames.append(TraceFrame(pc=i * 2, op=op, gas=gas, gasCost=0, depth=depth, stack=stack, memory=mem))
            depth -= 1
        else:
            op = "ADD" if rem % 3 == 0 else "SLOAD" if rem % 5 == 0 else "PUSH1"
            frames.append(TraceFrame(pc=i * 2, op=op, gas=gas, gasCost=3, depth=depth, stack=[hex(i), hex(i + 1)], memory=[]))
        gas -= 5
    return frames


def profile_trace_conversion(use_epona: bool, n_frames: int = 4000):
    from evm_trace import CallType, get_calltree_from_geth_trace
    rt = None
    if use_epona:
        import epona
        rt = epona.install(enable_zig_jit=False)
    frames = _make_synthetic_geth_trace(n_frames)
    prof = cProfile.Profile(time.process_time)
    t0 = time.perf_counter()
    prof.enable()
    tree = get_calltree_from_geth_trace(
        iter(frames),
        gas_limit=500_000,
        gas_cost=237_503,
        calldata=b"\xa9\x05\x9c\xbb" + b"\x00" * 64,
        address="0x" + "11" * 20,
        value=0,
        call_type=CallType.CALL,
    )
    prof.disable()
    wall_ms = (time.perf_counter() - t0) * 1000.0
    total, top = _top_exclusive(prof, 15)
    st = rt.stats() if rt is not None else {}
    if st and "tier3" in st:
        st["tier3"].pop("functions", None)
    return {
        "case": "ape_trace_conversion",
        "n_frames": n_frames,
        "subcalls": len(tree.calls),
        "epona": use_epona,
        "wall_ms": wall_ms,
        "cpu_s": total,
        "top": top,
        "stats": st,
    }


def profile_nested_abi(use_epona: bool, reps: int = 64):
    import eth_abi
    rt = None
    if use_epona:
        import epona
        rt = epona.install(enable_zig_jit=False)
    types = ["(uint256,uint256[])[]"]
    args = [[(i, [1, 2, 3, 4]) for i in range(12)]]
    flat_types = ["address", "uint256", "bytes"]
    flat_args = ["0x" + "22" * 20, 10**18, b"\xab" * 64]

    # Verify parity
    enc = eth_abi.encode(types, args)
    dec = eth_abi.decode(types, enc)
    assert len(dec[0]) == 12

    prof = cProfile.Profile(time.process_time)
    t0 = time.perf_counter()
    prof.enable()
    for _ in range(reps):
        raw = eth_abi.encode(types, args)
        _ = eth_abi.decode(types, raw)
    prof.disable()
    nested_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    for _ in range(reps * 4):
        raw_f = eth_abi.encode(flat_types, flat_args)
        _ = eth_abi.decode(flat_types, raw_f)
    flat_ms = (time.perf_counter() - t1) * 1000.0

    total, top = _top_exclusive(prof, 15)
    st = rt.stats() if rt is not None else {}
    if st and "tier3" in st:
        st["tier3"].pop("functions", None)
    return {
        "case": "nested_abi",
        "epona": use_epona,
        "nested_ms": nested_ms,
        "flat_ms": flat_ms,
        "cpu_s": total,
        "top": top,
        "stats": st,
    }


if __name__ == "__main__":
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "1"))})
    case = sys.argv[1]
    use_ep = sys.argv[2] == "epona"
    if case == "plugin":
        print(json.dumps(profile_plugin_init(use_ep)))
    elif case == "trace":
        print(json.dumps(profile_trace_conversion(use_ep)))
    elif case == "nested":
        print(json.dumps(profile_nested_abi(use_ep)))
    else:
        raise ValueError(case)
