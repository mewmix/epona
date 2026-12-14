"""Uncontended measurement of:
1. Full Ape plugin discovery (`ape.networks.ecosystem_names`) stock vs baseline Epona vs candidate Epona.
2. Warm-only (post-import) Ethereum codec throughput: nested ABI + preserved flat ABI, RLP, checksum/keccak.
3. True positive CPython 3.12 partial-region execution control (no closure freevars, >=32 scalar float ops).
"""
from __future__ import annotations
import argparse, gzip, hashlib, json, os, random, resource, statistics, subprocess, time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_SRC = Path("/tmp/cov-work/base-repo/src")
CAND_SRC = REPO_ROOT / "src"
PYETH = "/tmp/epona-eth/bin/python"
PY312 = "/tmp/epona-dev/bin/python"

def _pin():
    try: os.sched_setaffinity(0, {1})
    except OSError: pass

def _setup(mode, partial=False):
    if mode in ("epona_base", "epona_cand"):
        import epona
        rt = epona.install(enable_partial_execution=partial, enable_zig_jit=False)
        rt.__enter__()
        return rt
    return None

def _teardown(rt):
    if rt is None: return {}
    st = rt.stats()
    ph = 0
    try:
        from epona.native_loader import hook
        if hasattr(hook, "partial_stats"):
            ps = hook.partial_stats()
            ph = int(ps.get("hits", 0)) if isinstance(ps, dict) else 0
    except Exception: pass
    rt.__exit__(None, None, None)
    t1, t3 = st.get("tier1", {}), st.get("tier3", {})
    return {
        "tier1_hits": int(t1.get("hits", 0)),
        "tier1_fallbacks": int(t1.get("fallbacks", 0)),
        "tier3_hits": int(t3.get("native_hits", t3.get("hits", 0))),
        "tier3_eval_calls": int(t3.get("total_eval_calls", 0)),
        "partial_hits": ph,
    }

class _Box:
    __slots__ = ("scale",)
    def __init__(self, scale): self.scale = scale

def float_prefix_tail_attr(a, b, c, d, box):
    x0 = a + b
    x1 = c - d
    x2 = x0 * x1
    x3 = x2 + a * 1.25
    x4 = x3 - b * 0.75
    x5 = x4 * 1.1 + x0 * 0.3
    x6 = x5 - x1 * 0.4
    x7 = x6 * x2 + x3
    x8 = x7 * 0.5 - x4
    x9 = x8 + x5 * 0.25
    x10 = x9 - x6 * 0.125
    x11 = x10 + x7 * 0.0625
    x12 = x11 * 1.01 - x8 * 0.99
    x13 = x12 + x9 * 0.5 - x10 * 0.25
    x14 = x13 + x11 * 0.125 - x12 * 0.0625
    x15 = x14 * 0.9 + x13 * 0.1
    return x15 + box.scale

def float_prefix_tail_global(a, b, c, d):
    x0 = a + b
    x1 = c - d
    x2 = x0 * x1
    x3 = x2 + a * 1.25
    x4 = x3 - b * 0.75
    x5 = x4 * 1.1 + x0 * 0.3
    x6 = x5 - x1 * 0.4
    x7 = x6 * x2 + x3
    x8 = x7 * 0.5 - x4
    x9 = x8 + x5 * 0.25
    x10 = x9 - x6 * 0.125
    x11 = x10 + x7 * 0.0625
    x12 = x11 * 1.01 - x8 * 0.99
    x13 = x12 + x9 * 0.5 - x10 * 0.25
    x14 = x13 + x11 * 0.125 - x12 * 0.0625
    x15 = x14 * 0.9 + x13 * 0.1
    return round(x15, 6)

def _worker(task, mode, partial):
    _pin()
    t0 = time.perf_counter()
    rt = _setup(mode, partial)
    if task == "ape_full_plugin_discovery":
        tw0 = time.perf_counter()
        import ape
        ecos = sorted(ape.networks.ecosystem_names)
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = tuple(ecos)
    elif task == "warm_eth_abi_nested":
        import eth_abi
        types = ["(uint256,uint256[])[]"]
        payload = [[(i, [i + j for j in range(16)]) for i in range(64)]]
        tw0 = time.perf_counter()
        last = None
        for _ in range(64):
            enc = eth_abi.encode(types, payload)
            last = eth_abi.decode(types, enc)
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = (len(enc), last[0][-1][1][-1])
    elif task == "warm_eth_abi_flat":
        import eth_abi
        types = ["uint256", "address", "bytes", "uint256[]"]
        addr = "0x52908400098527886e0f7030069857d2e4169ee7"
        vals = [10**30 + 7, addr, b"epona-flat-abi" * 8, list(range(32))]
        tw0 = time.perf_counter()
        last = None
        for _ in range(256):
            enc = eth_abi.encode(types, vals)
            last = eth_abi.decode(types, enc)
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = (len(enc), last[0], len(last[3]))
    elif task == "warm_eth_rlp":
        import rlp
        tx = [b"\x01", b"\x04\xa8\x17\xc8\x00", b"\x52\x08", b"\xab" * 20, b"\x01\x00\x00", b"\xde\xad" * 32, [b"a", b"bc", b"def"]]
        tw0 = time.perf_counter()
        last = None
        for _ in range(256):
            enc = rlp.encode(tx)
            last = rlp.decode(enc)
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = (len(enc), len(last))
    elif task == "warm_eth_checksum_keccak":
        from eth_utils import keccak, to_checksum_address
        addrs = [f"0x{i:040x}" for i in range(1, 129)]
        tw0 = time.perf_counter()
        s = 0
        for _ in range(4):
            for a in addrs:
                s += keccak(text=to_checksum_address(a))[0]
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = s
    elif task == "partial_float_prefix_pos":
        tw0 = time.perf_counter()
        acc = 0.0
        for i in range(40000):
            acc += float_prefix_tail_global(1.1 + (i & 7) * 0.1, 2.2, 3.3, 4.4)
        work_ms = (time.perf_counter() - tw0) * 1000.0
        out = round(acc, 4)
    else:
        raise ValueError(task)
    stats = _teardown(rt)
    proc_ms = (time.perf_counter() - t0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "task": task, "mode": mode, "partial": partial,
        "proc_ms": proc_ms, "work_ms": work_ms, "max_rss_kb": rss_kb,
        "digest": hashlib.sha256(repr(out).encode()).hexdigest()[:16], **stats,
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker")
    ap.add_argument("--mode", default="stock")
    ap.add_argument("--partial", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("benchmarks/competitive/results/adaptive-coverage/ape_full_and_partial.jsonl.gz"))
    args = ap.parse_args()
    if args.worker:
        print(json.dumps(_worker(args.worker, args.mode, args.partial)))
        return

    rng = random.Random(42)
    recs = []
    # 1. Ape full plugin discovery (3 blocks) + warm codecs (5 blocks)
    ape_cfgs = [
        ("stock_312", PYETH, None, "stock", False),
        ("epona_base_312", PYETH, str(BASE_SRC), "epona_base", False),
        ("epona_cand_312", PYETH, str(CAND_SRC), "epona_cand", False),
    ]
    for task, blocks in [
        ("ape_full_plugin_discovery", 3),
        ("warm_eth_abi_nested", 5),
        ("warm_eth_abi_flat", 5),
        ("warm_eth_rlp", 5),
        ("warm_eth_checksum_keccak", 5),
    ]:
        for b in range(blocks):
            order = list(ape_cfgs); rng.shuffle(order)
            for lbl, py, pp, mode, partial in order:
                env = os.environ.copy()
                if pp: env["PYTHONPATH"] = pp
                else: env.pop("PYTHONPATH", None)
                t0 = time.perf_counter()
                p = subprocess.run([py, str(Path(__file__).resolve()), "--worker", task, "--mode", mode], env=env, capture_output=True, text=True, check=True)
                rec = json.loads(p.stdout.strip().splitlines()[-1])
                rec["outer_wall_ms"] = (time.perf_counter() - t0) * 1000.0
                rec["label"] = lbl; rec["block"] = b
                recs.append(rec)
        by = {}
        for r in recs:
            if r["task"] == task: by.setdefault(r["label"], []).append(r)
        print(f"[ape+] {task:26s} | " + " | ".join(
            f"{k}=p:{statistics.median(x['outer_wall_ms'] for x in v):.1f}ms w:{statistics.median(x['work_ms'] for x in v):.2f}ms h:{v[0].get('tier1_hits',0)+v[0].get('tier3_hits',0)}"
            for k, v in by.items()
        ), flush=True)

    # 2. Positive partial execution control on 3.12 (5 blocks)
    part_cfgs = [
        ("stock_312", PY312, None, "stock", False),
        ("epona_cand_312", PY312, str(CAND_SRC), "epona_cand", False),
        ("epona_partial_312", PY312, str(CAND_SRC), "epona_cand", True),
    ]
    for b in range(5):
        order = list(part_cfgs); rng.shuffle(order)
        for lbl, py, pp, mode, partial in order:
            env = os.environ.copy()
            if pp: env["PYTHONPATH"] = pp
            else: env.pop("PYTHONPATH", None)
            cmd = [py, str(Path(__file__).resolve()), "--worker", "partial_float_prefix_pos", "--mode", mode]
            if partial: cmd.append("--partial")
            t0 = time.perf_counter()
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
            rec = json.loads(p.stdout.strip().splitlines()[-1])
            rec["outer_wall_ms"] = (time.perf_counter() - t0) * 1000.0
            rec["label"] = lbl; rec["block"] = b
            recs.append(rec)
    by = {}
    for r in recs:
        if r["task"] == "partial_float_prefix_pos": by.setdefault(r["label"], []).append(r)
    print("[part+] partial_float_prefix_pos | " + " | ".join(
        f"{k}=p:{statistics.median(x['outer_wall_ms'] for x in v):.1f}ms w:{statistics.median(x['work_ms'] for x in v):.2f}ms ph:{v[0].get('partial_hits',0)} h:{v[0].get('tier3_hits',0)}"
        for k, v in by.items()
    ), flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.out, "wt", encoding="utf-8") as fh:
        for r in recs: fh.write(json.dumps(r) + "\n")
    print(f"Wrote {len(recs)} records to {args.out}")

if __name__ == "__main__":
    main()
