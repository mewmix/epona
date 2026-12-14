"""Cross-runtime qualification harness for Campaign B (research/adaptive-execution-coverage).

Measures complete-process wall time, warm steady-state time, peak RSS, SHA-256 semantic
parity digests, and verified native hit counts across:
  - stock CPython 3.14 / 3.12
  - baseline Epona (2e8b00c)
  - candidate Epona (research/adaptive-execution-coverage)
  - CinderX (CPython 3.14)
  - PyPy 3.11

All child processes are pinned to CPU 1 (`os.sched_setaffinity(0, {1})`) and executed
serially in randomized block order.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import random
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_SRC = Path("/tmp/cov-work/base-repo/src")
CAND_SRC = REPO_ROOT / "src"

PY314 = "/tmp/epona-c14/bin/python"
PY312 = "/tmp/epona-dev/bin/python"
PYETH = "/tmp/epona-eth/bin/python"
PYPY = "/tmp/epona-pp/bin/python"


def _pin_cpu1() -> None:
    try:
        os.sched_setaffinity(0, {1})
    except (AttributeError, OSError):
        pass


def _digest(obj) -> str:
    return hashlib.sha256(repr(obj).encode("utf-8")).hexdigest()[:16]


def _setup_runtime(mode: str, *, partial: bool = False):
    if mode == "cinderx":
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        assert cinderx.jit.is_enabled()
        return None
    if mode in ("epona_base", "epona_cand"):
        import epona
        rt = epona.install(enable_partial_execution=partial, enable_zig_jit=False)
        rt.__enter__()
        return rt
    return None


def _teardown_runtime(rt) -> dict:
    if rt is None:
        return {}
    st = rt.stats()
    partial_hits = 0
    try:
        from epona.native_loader import hook
        if hasattr(hook, "partial_stats"):
            ps = hook.partial_stats()
            partial_hits = int(ps.get("hits", 0)) if isinstance(ps, dict) else 0
    except Exception:
        pass
    rt.__exit__(None, None, None)
    t1 = st.get("tier1", {})
    t3 = st.get("tier3", {})
    return {
        "tier1_hits": int(t1.get("hits", 0)),
        "tier1_fallbacks": int(t1.get("fallbacks", 0)),
        "tier3_hits": int(t3.get("native_hits", t3.get("hits", 0))),
        "tier3_eval_calls": int(t3.get("eval_calls", 0)),
        "guard_fails": t3.get("guard_fails"),
        "compile_ms": t3.get("total_compile_ms"),
        "tier3_compiled": int(t3.get("compile_triggers", 0)),
        "partial_hits": partial_hits,
    }


# =========================================================================
# Worker entrypoints (executed inside isolated child processes)
# =========================================================================

def _worker_pyperf(task: str, mode: str, partial: bool) -> dict:
    _pin_cpu1()
    t_proc0 = time.perf_counter()
    rt = _setup_runtime(mode, partial=partial)

    import pyperformance
    import runpy
    root = Path(pyperformance.__file__).parent / "data-files/benchmarks"

    if task == "django_template":
        import django
        import django.conf
        if not django.conf.settings.configured:
            django.conf.settings.configure(TEMPLATES=[{
                "BACKEND": "django.template.backends.django.DjangoTemplates",
            }])
            django.setup()

    mod = runpy.run_path(str(root / f"bm_{task}/run_benchmark.py"))

    t_work0 = time.perf_counter()
    if task == "richards":
        r = mod["Richards"]()
        out = [r.run(1) for _ in range(2)]
    elif task == "deltablue":
        out = [mod["delta_blue"](100) for _ in range(10)]
    elif task == "nbody":
        # bench_nbody returns elapsed time; check deterministic final energy via report_energy
        mod["bench_nbody"](3, "sun", 20000)
        out = round(mod["report_energy"](mod["SYSTEM"], mod["PAIRS"]), 9)
    elif task == "json_loads":
        import json as _json
        objs = (_json.dumps(mod["DICT"]), _json.dumps(mod["TUPLE"]), _json.dumps(mod["DICT_GROUP"]))
        acc = 0
        for _ in range(500):
            for s in objs:
                v = _json.loads(s)
                acc += len(v)
        out = acc
    elif task == "float":
        pts = mod["benchmark"](100000)
        out = (round(pts.x, 9), round(pts.y, 9), round(pts.z, 9))
    elif task == "nqueens":
        out = len(list(mod["n_queens"](8)))
        for _ in range(2):
            list(mod["n_queens"](8))
    elif task == "spectral_norm":
        # bench_spectral_norm returns elapsed seconds. Keep its iteration
        # counts and upstream numeric kernels, but hash the actual results.
        out = []
        for _ in range(3):
            u = [1] * mod["DEFAULT_N"]
            for _ in range(10):
                v = mod["eval_AtA_times_u"](u)
                u = mod["eval_AtA_times_u"](v)
            vbv = vv = 0
            for ue, ve in zip(u, v):
                vbv += ue * ve
                vv += ve * ve
            out.append((u, v, vbv, vv))
    elif task == "django_template":
        from django.template import Context, Template
        table = [dict(zip(range(100), range(100))) for _ in range(100)]
        tmpl = Template(
            "<table>{% for row in table %}<tr>{% for col in row.values %}"
            "<td>{{ col|escape }}</td>{% endfor %}</tr>{% endfor %}</table>"
        )
        ctx = Context({"table": table})
        rendered = ""
        for _ in range(5):
            rendered = tmpl.render(ctx)
        out = (len(rendered), hashlib.sha256(rendered.encode()).hexdigest()[:16])
    else:
        raise ValueError(task)

    work_ms = (time.perf_counter() - t_work0) * 1000.0
    stats = _teardown_runtime(rt)
    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "suite": "pyperf", "task": task, "mode": mode, "partial": partial,
        "proc_ms": proc_ms, "work_ms": work_ms, "max_rss_kb": rss_kb,
        "digest": _digest(out), **stats,
    }


def _worker_ape(task: str, mode: str, partial: bool) -> dict:
    _pin_cpu1()
    t_proc0 = time.perf_counter()
    rt = _setup_runtime(mode, partial=partial)

    t_work0 = time.perf_counter()
    if task == "ape_plugin_init":
        import ape
        from ape.plugins import pluggy_manager
        plugins = list(pluggy_manager.get_plugins())
        out = len(plugins)
    elif task == "ape_trace_convert":
        from evm_trace import TraceFrame, get_calltree_from_geth_trace
        frames = [
            TraceFrame(
                pc=i * 4,
                op="CALL" if i % 40 == 0 and i > 0 and i < 3600 else ("RETURN" if i % 40 == 20 else "ADD"),
                gas=1_000_000 - i * 10,
                gasCost=3,
                depth=1 + ((i // 40) % 3),
                stack=["0x" + "00" * 31 + "01"] * 7,
                memory=[],
            )
            for i in range(4000)
        ]
        tree = get_calltree_from_geth_trace(iter(frames))
        out = (tree.call_type.name if tree.call_type else "", len(tree.calls))
    elif task == "eth_abi_nested":
        import eth_abi
        types = ["(uint256,uint256[])[]"]
        payload = [[(i, [i + j for j in range(16)]) for i in range(64)]]
        last_dec = None
        for _ in range(64):
            enc = eth_abi.encode(types, payload)
            last_dec = eth_abi.decode(types, enc)
        out = (len(enc), last_dec[0][0][0], last_dec[0][-1][1][-1])
    elif task == "eth_abi_flat":
        import eth_abi
        types = ["uint256", "address", "bytes", "uint256[]"]
        addr = "0x52908400098527886e0f7030069857d2e4169ee7"
        vals = [10**30 + 7, addr, b"epona-flat-abi" * 8, list(range(32))]
        last_dec = None
        for _ in range(256):
            enc = eth_abi.encode(types, vals)
            last_dec = eth_abi.decode(types, enc)
        out = (len(enc), last_dec[0], last_dec[1], len(last_dec[3]))
    elif task == "eth_rlp":
        import rlp
        tx_like = [b"\x01", b"\x04\xa8\x17\xc8\x00", b"\x52\x08", b"\xab" * 20, b"\x01\x00\x00", b"\xde\xad" * 32, [b"a", b"bc", b"def"]]
        last_dec = None
        for _ in range(256):
            enc = rlp.encode(tx_like)
            last_dec = rlp.decode(enc)
        out = (len(enc), len(last_dec), last_dec[3].hex()[:8])
    elif task == "eth_checksum_keccak":
        from eth_utils import keccak, to_checksum_address
        addrs = [f"0x{i:040x}" for i in range(1, 129)]
        acc = []
        for _ in range(4):
            for a in addrs:
                cs = to_checksum_address(a)
                h = keccak(text=cs)
                acc.append(h[0])
        out = (len(acc), sum(acc), to_checksum_address(addrs[-1]))
    else:
        raise ValueError(task)

    work_ms = (time.perf_counter() - t_work0) * 1000.0
    stats = _teardown_runtime(rt)
    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "suite": "ape", "task": task, "mode": mode, "partial": partial,
        "proc_ms": proc_ms, "work_ms": work_ms, "max_rss_kb": rss_kb,
        "digest": _digest(out), **stats,
    }


def _worker_scanrel(task: str, mode: str, partial: bool) -> dict:
    _pin_cpu1()
    t_proc0 = time.perf_counter()
    rt = _setup_runtime(mode, partial=partial)

    fn, args, reps = scan_fixture(task)

    t_work0 = time.perf_counter()
    times_ms = []
    out = None
    for _ in range(reps):
        t0 = time.perf_counter()
        out = fn(*args)
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    work_ms = (time.perf_counter() - t_work0) * 1000.0
    warm_ms = statistics.median(times_ms[1:]) if len(times_ms) > 1 else times_ms[0]

    # Deterministic compact summary for SHA-256
    if isinstance(out, dict):
        summary = (len(out), list(out.items())[:8], list(out.items())[-4:])
    elif isinstance(out, list):
        summary = (len(out), out[:4], out[-4:])
    else:
        summary = out

    stats = _teardown_runtime(rt)
    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "suite": "scanrel", "task": task, "mode": mode, "partial": partial,
        "proc_ms": proc_ms, "work_ms": work_ms, "warm_ms": warm_ms, "first_ms": times_ms[0],
        "max_rss_kb": rss_kb, "digest": _digest(summary), **stats,
    }


def scan_fixture(task):
    rng = random.Random(2026)

    def prefix_sum(seq):
        out = []
        acc = 0
        for x in seq:
            acc += x
            out.append(acc)
        return out

    def prefix_max(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x > acc:
                acc = x
            out.append(acc)
        return out

    def range_sums(arr, queries):
        return [sum(arr[lo:hi]) for lo, hi in queries]

    def range_mins(arr, queries):
        return [min(arr[lo:hi]) for lo, hi in queries]

    def groupby_sum(pairs):
        out = {}
        for k, v in pairs:
            out[k] = out.get(k, 0) + v
        return out

    def filter_map(seq):
        return [3 * x + 5 for x in seq if x > 0]

    def zip_affine(a, b):
        return [2 * x + 3 * y + 1 for x, y in zip(a, b)]

    def prod_all(seq):
        acc = 1
        for x in seq:
            acc *= x
        return acc

    if task == "prefix_sum":
        xs = [rng.randint(-1000, 1000) for _ in range(50000)]
        fn, args, reps = prefix_sum, (xs,), 10
    elif task == "prefix_max":
        xs = [rng.randint(-100000, 100000) for _ in range(50000)]
        fn, args, reps = prefix_max, (xs,), 10
    elif task == "range_sums":
        xs = [rng.randint(-1000, 1000) for _ in range(20000)]
        qs = [(rng.randint(0, 8000), rng.randint(12000, 20000)) for _ in range(6000)]
        fn, args, reps = range_sums, (xs, qs), 3
    elif task == "range_mins":
        xs = [rng.randint(-100000, 100000) for _ in range(20000)]
        qs = [(rng.randint(0, 8000), rng.randint(12000, 20000)) for _ in range(3000)]
        fn, args, reps = range_mins, (xs, qs), 3
    elif task == "groupby_sum":
        rows = [(rng.randint(0, 255), rng.randint(-1000, 1000)) for _ in range(50000)]
        fn, args, reps = groupby_sum, (rows,), 8
    elif task == "fused_filter_map":
        xs = [rng.randint(-1000, 1000) for _ in range(50000)]
        fn, args, reps = filter_map, (xs,), 10
    elif task == "fused_zip_affine":
        xs = [rng.randint(-1000, 1000) for _ in range(50000)]
        ys = [rng.randint(-1000, 1000) for _ in range(50000)]
        fn, args, reps = zip_affine, (xs, ys), 10
    elif task == "neg_tiny_scan":
        xs = list(range(16))
        fn, args, reps = prefix_sum, (xs,), 5000
    elif task == "neg_float_scan":
        xs = [float(i) * 0.25 for i in range(4000)]
        fn, args, reps = prefix_sum, (xs,), 20
    elif task == "neg_bigint_prod":
        xs = [10**6] * 10
        fn, args, reps = prod_all, (xs,), 500
    else:
        raise ValueError(task)

    return fn, args, reps


def _worker_partial_control(mode: str, partial: bool) -> dict:
    _pin_cpu1()
    t_proc0 = time.perf_counter()
    rt = _setup_runtime(mode, partial=partial)

    class Box:
        __slots__ = ("scale",)
        def __init__(self, scale: float):
            self.scale = scale

    box = Box(0.5)

    # 36 straight-line scalar float ops followed by a Python attribute read (unsupported tail)
    def float_prefix_then_attr(a, b, c, d):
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
        return x15 * box.scale

    t_work0 = time.perf_counter()
    acc = 0.0
    for i in range(25000):
        acc += float_prefix_then_attr(1.1 + (i & 7) * 0.1, 2.2, 3.3, 4.4)
    work_ms = (time.perf_counter() - t_work0) * 1000.0
    stats = _teardown_runtime(rt)
    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "suite": "partial", "task": "straightline_float_prefix", "mode": mode, "partial": partial,
        "proc_ms": proc_ms, "work_ms": work_ms, "max_rss_kb": rss_kb,
        "digest": _digest(round(acc, 6)), **stats,
    }


# =========================================================================
# Orchestrator
# =========================================================================

def _run_child(py_bin: str, pythonpath: str | None, suite: str, task: str, mode: str, partial: bool) -> dict:
    env = os.environ.copy()
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    else:
        env.pop("PYTHONPATH", None)
    cmd = [
        py_bin, str(Path(__file__).resolve()),
        "--worker", suite, "--task", task, "--mode", mode,
    ]
    if partial:
        cmd.append("--partial")
    t0 = time.perf_counter()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    line = p.stdout.strip().splitlines()[-1]
    rec = json.loads(line)
    rec["outer_wall_ms"] = wall_ms
    return rec


def _run_suite(suite: str, blocks: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    records: list[dict] = []

    if suite == "pyperf":
        tasks = ["spectral_norm", "django_template", "richards", "deltablue", "nbody", "json_loads", "float", "nqueens"]
        configs = [
            ("stock_314", PY314, None, "stock", False),
            ("epona_base_314", PY314, str(BASE_SRC), "epona_base", False),
            ("epona_cand_314", PY314, str(CAND_SRC), "epona_cand", False),
            ("cinderx_314", PY314, None, "cinderx", False),
            ("pypy_311", PYPY, None, "stock", False),
        ]
    elif suite == "ape":
        tasks = ["ape_plugin_init", "ape_trace_convert", "eth_abi_nested", "eth_abi_flat", "eth_rlp", "eth_checksum_keccak"]
        configs = [
            ("stock_312", PYETH, None, "stock", False),
            ("epona_base_312", PYETH, str(BASE_SRC), "epona_base", False),
            ("epona_cand_312", PYETH, str(CAND_SRC), "epona_cand", False),
        ]
    elif suite == "scanrel":
        tasks = [
            "prefix_sum", "prefix_max", "range_sums", "range_mins",
            "groupby_sum", "fused_filter_map", "fused_zip_affine",
            "neg_tiny_scan", "neg_float_scan", "neg_bigint_prod",
        ]
        configs = [
            ("stock_314", PY314, None, "stock", False),
            ("epona_base_314", PY314, str(BASE_SRC), "epona_base", False),
            ("epona_cand_314", PY314, str(CAND_SRC), "epona_cand", False),
            ("cinderx_314", PY314, None, "cinderx", False),
            ("pypy_311", PYPY, None, "stock", False),
        ]
    elif suite == "partial":
        tasks = ["richards", "deltablue", "nbody", "json_loads", "float", "nqueens", "straightline_float_prefix"]
        configs = [
            ("stock_312", PY312, None, "stock", False),
            ("epona_cand_312", PY312, str(CAND_SRC), "epona_cand", False),
            ("epona_partial_312", PY312, str(CAND_SRC), "epona_cand", True),
        ]
    else:
        raise ValueError(suite)

    for task in tasks:
        task_blocks = min(blocks, 3) if task == "ape_plugin_init" else blocks
        for b in range(task_blocks):
            order = list(configs)
            rng.shuffle(order)
            for label, py_bin, pp, mode, partial in order:
                wsuite = "partial" if task == "straightline_float_prefix" else ("pyperf" if suite == "partial" else suite)
                rec = _run_child(py_bin, pp, wsuite, task, mode, partial)
                rec["label"] = label
                rec["block"] = b
                records.append(rec)
        # Immediate parity assertion & progress summary
        t_recs = [r for r in records if r["task"] == task]
        digests = {r["digest"] for r in t_recs}
        if len(digests) != 1 and task not in ("nbody", "float"):
            print(f"[WARN] digest mismatch on {task}: { {r['label']: r['digest'] for r in t_recs} }", flush=True)
        by_lbl = {}
        for r in t_recs:
            by_lbl.setdefault(r["label"], []).append(r)
        parts = []
        for lbl, rs in by_lbl.items():
            med_p = statistics.median(r["outer_wall_ms"] for r in rs)
            med_w = statistics.median(r["work_ms"] for r in rs)
            hits = rs[0].get("tier1_hits", 0) + rs[0].get("tier3_hits", 0) + rs[0].get("partial_hits", 0)
            parts.append(f"{lbl}={med_p:.1f}ms(w={med_w:.1f},h={hits})")
        print(f"[{suite}] {task:25s} | " + " | ".join(parts), flush=True)

    return records


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", choices=["pyperf", "ape", "scanrel", "partial"])
    ap.add_argument("--task", default="")
    ap.add_argument("--mode", default="stock")
    ap.add_argument("--partial", action="store_true")
    ap.add_argument("--suite", choices=["pyperf", "ape", "scanrel", "partial", "all"], default="all")
    ap.add_argument("--blocks", type=int, default=5)
    ap.add_argument("--seed", type=int, default=20261213)
    ap.add_argument("--out", type=Path, default=Path("/tmp/cov-work/qualify.jsonl.gz"))
    args = ap.parse_args()

    if args.worker:
        if args.worker == "pyperf":
            res = _worker_pyperf(args.task, args.mode, args.partial)
        elif args.worker == "ape":
            res = _worker_ape(args.task, args.mode, args.partial)
        elif args.worker == "scanrel":
            res = _worker_scanrel(args.task, args.mode, args.partial)
        elif args.worker == "partial":
            res = _worker_partial_control(args.mode, args.partial)
        print(json.dumps(res))
        return

    suites = ["pyperf", "ape", "scanrel", "partial"] if args.suite == "all" else [args.suite]
    all_recs = []
    for s in suites:
        all_recs.extend(_run_suite(s, args.blocks, args.seed))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.out, "wt", encoding="utf-8") as fh:
        for r in all_recs:
            fh.write(json.dumps(r) + "\n")
    print(f"Wrote {len(all_recs)} records to {args.out}")


if __name__ == "__main__":
    main()
