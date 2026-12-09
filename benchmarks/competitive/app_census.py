"""P0.2 Time-weighted application census and paired overhead audit.

For each substantial Python application workload, collects:
  1. Paired Stock vs Compiler-Free Epona wall times + native hit telemetry.
  2. Separate cProfile + bytecode/argument census attributing exclusive and
     inclusive time by function, module, call count, static rejection reason,
     unsupported opcodes/attrs, observed argument types, and recoverable time.
"""

from __future__ import annotations

import cProfile
import dis
import json
import os
import pstats
import random
import statistics
import subprocess
import sys
import time
import types
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMP_DIR = Path(__file__).resolve().parent


def build_workload(name: str):
    if name.startswith("ethereum-"):
        sys.path.insert(0, str(COMP_DIR))
        from ethereum_workloads import setup as setup_eth
        fn, args = setup_eth(name)
        iters = 200 if name != "ethereum-sign-recover" else 40
        return fn, args, iters

    if name == "django_template":
        import django
        from django.conf import settings
        if not settings.configured:
            settings.configure(
                TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}],
            )
            django.setup()
        from django.template import Context, Template
        tpl = Template(
            "<table>{% for row in table %}<tr>"
            "{% for col in row %}<td>{{ col|escape }}</td>{% endfor %}"
            "</tr>{% endfor %}</table>"
        )
        ctx = Context({"table": [[f"cell-{r}-{c}" for c in range(10)] for r in range(80)]})
        return tpl.render, (ctx,), 25

    if name == "sqlalchemy_compile":
        import sqlalchemy as sa
        meta = sa.MetaData()
        users = sa.Table(
            "users", meta,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("name", sa.String(64)),
            sa.Column("score", sa.Float),
            sa.Column("active", sa.Boolean),
        )
        orders = sa.Table(
            "orders", meta,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id")),
            sa.Column("amount", sa.Integer),
        )

        def compile_queries():
            out = []
            for i in range(40):
                q = (
                    sa.select(users.c.id, users.c.name, sa.func.sum(orders.c.amount).label("tot"))
                    .select_from(users.join(orders, users.c.id == orders.c.user_id))
                    .where(users.c.active == True, users.c.score > float(i))  # noqa: E712
                    .group_by(users.c.id, users.c.name)
                    .order_by(sa.desc("tot"))
                    .limit(25)
                )
                c = q.compile()
                out.append((str(c), c.params))
            return len(out)

        return compile_queries, (), 15

    if name == "jinja2_render":
        import jinja2
        env = jinja2.Environment(autoescape=True)
        tpl = env.from_string(
            "<table>{% for row in table %}<tr>"
            "{% for col in row %}<td>{{ col }}</td>{% endfor %}"
            "</tr>{% endfor %}</table>"
        )
        table = [[f"cell-{r}-{c}&<>" for c in range(12)] for r in range(100)]
        return tpl.render, ({"table": table},), 40

    if name == "sympy_expand":
        import sympy as sp
        x, y, z = sp.symbols("x y z")
        expr = (x + 2 * y - 3 * z + 1) ** 4

        def run_sympy():
            e = sp.expand(expr)
            d = sp.diff(e, x, 2) + sp.diff(e, y, 2)
            return sp.simplify(d.subs({x: 3, y: -2, z: 1}))

        return run_sympy, (), 10

    if name == "networkx_graph":
        import networkx as nx
        rng = random.Random(42)
        G = nx.Graph()
        n = 400
        for i in range(n):
            for j in range(1, 6):
                G.add_edge(i, (i + j * 7) % n, weight=rng.randint(1, 50))
            G.add_edge(i, rng.randrange(n), weight=rng.randint(1, 50))

        def run_nx():
            d = nx.single_source_dijkstra_path_length(G, 0)
            bc = nx.betweenness_centrality(G, k=30, seed=42)
            tri = sum(nx.triangles(G).values())
            return len(d), round(sum(bc.values()), 6), tri

        return run_nx, (), 5

    if name == "black_format":
        import black
        src = (ROOT / "src" / "epona" / "tier3" / "optimizer.py").read_text(encoding="utf-8")
        mode = black.Mode()
        return (lambda s: black.format_str(s, mode=mode)), (src,), 6

    if name == "pygments_highlight":
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import PythonLexer
        src = (ROOT / "src" / "epona" / "tier3" / "lifter.py").read_text(encoding="utf-8")[:15000]
        lexer = PythonLexer()
        fmt = HtmlFormatter()
        return highlight, (src, lexer, fmt), 15

    if name.startswith("pyperf_"):
        bench = name[len("pyperf_"):]
        import pyperformance
        bdir = Path(pyperformance.__file__).resolve().parent / "data-files" / "benchmarks" / f"bm_{bench}"
        sys.path.insert(0, str(bdir))
        import importlib
        mod = importlib.import_module("run_benchmark")
        if bench == "richards":
            r = mod.Richards()
            return r.run, (1,), 10
        if bench == "deltablue":
            return mod.delta_blue, (100,), 25
        if bench == "nbody":
            return mod.bench_nbody, (1, "sun", 20000), 10
        if bench == "spectral_norm":
            def run_sn():
                u = [1.0] * 130
                for _ in range(10):
                    v = mod.eval_AtA_times_u(u)
                    u = mod.eval_AtA_times_u(v)
                return sum(u)
            return run_sn, (), 15
        if bench == "fannkuch":
            return mod.fannkuch, (8,), 15
        if bench == "float":
            return mod.benchmark, (5000,), 10
        if bench == "raytrace":
            return mod.bench_raytrace, (1, 60, 60, None), 5
        if bench == "meteor_contest":
            board, cti, pieces = mod.get_puzzle(mod.WIDTH, mod.HEIGHT)
            fps = mod.get_footprints(board, cti, pieces)
            se_nh = mod.get_senh(board, cti)
            return mod.bench_meteor_contest, (1, board, pieces, mod.SOLVE_ARG, fps, se_nh), 1
        raise ValueError(f"Unsupported pyperf bench: {bench}")

    raise ValueError(f"Unknown workload: {name}")


_SUPPORTED_MATH_ATTRS = frozenset((
    "append", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2",
    "radians", "degrees", "exp", "log", "log2", "log10", "fabs", "floor",
    "ceil", "hypot", "pi", "e", "tau",
))


def analyze_code_object(code: types.CodeType) -> dict:
    sys.path.insert(0, str(ROOT / "src"))
    from epona.tier3.bytecode_frontend import INLINE_CACHES, SUPPORTED_OPCODES, check_code_static_eligibility

    reasons = []
    if code.co_flags & (0x04 | 0x08):
        reasons.append("varargs_or_kwargs")
    if code.co_flags & (0x20 | 0x80 | 0x100 | 0x200):
        reasons.append("generator_or_coroutine")
    if code.co_kwonlyargcount != 0:
        reasons.append("kwonly_args")
    if code.co_argcount > 8:
        reasons.append("gt8_args")
    if code.co_cellvars:
        reasons.append("inner_closure_cellvars")
    if code.co_exceptiontable:
        reasons.append("try_except_or_with")

    bc = code.co_code
    n = len(bc)
    unsupported_ops = Counter()
    unsupported_attrs = Counter()
    has_loop = False
    ext = 0
    i = 0
    op_ext = dis.opmap.get("EXTENDED_ARG", -1)
    op_load_attr = dis.opmap.get("LOAD_ATTR", -1)
    op_for_iter = dis.opmap.get("FOR_ITER", -1)
    op_jb = dis.opmap.get("JUMP_BACKWARD", -1)
    op_jbni = dis.opmap.get("JUMP_BACKWARD_NO_INTERRUPT", -1)
    while i < n:
        op = bc[i]
        arg = bc[i + 1]
        if op == op_ext:
            ext = (ext << 8) | arg
            i += 2
            continue
        full_arg = (ext << 8) | arg
        ext = 0
        if op in (op_for_iter, op_jb, op_jbni):
            has_loop = True
        if op not in SUPPORTED_OPCODES:
            unsupported_ops[dis.opname[op]] += 1
        elif op == op_load_attr:
            idx = full_arg >> 1 if sys.version_info >= (3, 12) else full_arg
            if 0 <= idx < len(code.co_names):
                aname = code.co_names[idx]
                if aname not in _SUPPORTED_MATH_ATTRS:
                    unsupported_attrs[aname] += 1
        i += 2 + (INLINE_CACHES[op] << 1)

    if unsupported_ops:
        reasons.append("unsupported_opcodes")
    if unsupported_attrs:
        reasons.append("unsupported_attr_access")
    if not reasons:
        static_msg = check_code_static_eligibility(code)
        if static_msg:
            reasons.append(f"static:{static_msg}")

    # Primary capability family classification
    if "generator_or_coroutine" in reasons:
        primary = "generator_iterator"
    elif any(op in unsupported_ops for op in ("LOAD_SUPER_ATTR", "STORE_ATTR", "DELETE_ATTR")) or unsupported_attrs:
        primary = "object_attr_method_dispatch"
    elif any(op in unsupported_ops for op in ("BUILD_MAP", "BUILD_CONST_KEY_MAP", "DICT_UPDATE", "DICT_MERGE", "BUILD_SET", "SET_ADD", "CONTAINS_OP")):
        primary = "dict_set_containers"
    elif "varargs_or_kwargs" in reasons or "kwonly_args" in reasons or any(op in unsupported_ops for op in ("KW_NAMES", "CALL_FUNCTION_EX")):
        primary = "kwargs_varargs_calls"
    elif "try_except_or_with" in reasons:
        primary = "try_except_control_flow"
    elif any(op in unsupported_ops for op in ("FORMAT_VALUE", "BUILD_STRING", "BUILD_SLICE")):
        primary = "string_slice_ops"
    elif any(op in unsupported_ops for op in ("MAKE_FUNCTION", "LOAD_BUILD_CLASS", "IMPORT_NAME")):
        primary = "dynamic_def_import"
    elif reasons:
        primary = reasons[0]
    else:
        primary = "passed_static_screen"

    return {
        "has_loop": has_loop,
        "reasons": reasons,
        "primary_blocker": primary,
        "unsupported_ops": dict(unsupported_ops.most_common(5)),
        "unsupported_attrs": dict(unsupported_attrs.most_common(5)),
    }


def worker_census(name: str):
    fn, args, iters = build_workload(name)
    # Warm 1 call
    fn(*args)

    # 1. cProfile pass to get exact inclusive/exclusive time and call counts per function
    pr = cProfile.Profile()
    pr.enable()
    t0 = time.perf_counter_ns()
    for _ in range(iters):
        fn(*args)
    t1 = time.perf_counter_ns()
    pr.disable()
    total_wall_ms = (t1 - t0) / 1e6

    # Map (filename, lineno, name) -> live CodeType captured during argument sampling
    code_index: dict[tuple[str, int, str], types.CodeType] = {}

    # 2. Sample runtime argument types and capture code objects on 1 iteration using sys.setprofile
    observed_args: dict[tuple[str, int, str], Counter] = defaultdict(Counter)
    sample_counts: Counter = Counter()

    def _arg_sampler(frame, event, arg):
        if event != "call":
            return
        co = frame.f_code
        key = (co.co_filename, co.co_firstlineno, co.co_name)
        if key not in code_index:
            code_index[key] = co
        if sample_counts[key] >= 8:
            return
        sample_counts[key] += 1
        locs = frame.f_locals
        sig = tuple(type(locs[nm]).__name__ if nm in locs else "?" for nm in co.co_varnames[:co.co_argcount])
        observed_args[key][sig] += 1

    sys.setprofile(_arg_sampler)
    try:
        fn(*args)
    finally:
        sys.setprofile(None)

    stats = pstats.Stats(pr)
    rows = []
    total_prof_s = sum(tt for (_, _, tt, _, _) in stats.stats.values()) or 1e-9
    c_ext_time_s = 0.0
    py_time_s = 0.0
    blocker_time_s: Counter = Counter()

    for (filename, lineno, funcname), (cc, nc, tt, ct, callers) in sorted(
        stats.stats.items(), key=lambda kv: kv[1][2], reverse=True
    ):
        is_c = filename == "~" or lineno == 0
        if is_c:
            c_ext_time_s += tt
            blocker_time_s["c_builtin_or_extension"] += tt
            continue
        py_time_s += tt
        co = code_index.get((filename, lineno, funcname))
        if co is not None:
            info = analyze_code_object(co)
            blocker = info["primary_blocker"]
            arg_sigs = [list(s) for s, _ in observed_args.get((filename, lineno, funcname), Counter()).most_common(2)]
            if blocker == "passed_static_screen":
                # Check if observed args are non-primitive objects (e.g., self/dict/set)
                prim = {"int", "float", "bool", "bytes", "bytearray", "str", "list", "tuple", "range", "NoneType"}
                if arg_sigs and any(t not in prim for t in arg_sigs[0]):
                    blocker = "object_arg_types"
                elif not info["has_loop"]:
                    blocker = "loop_free_helper"
                else:
                    blocker = "passed_static_needs_kernel_or_jit"
        else:
            info = {"has_loop": False, "reasons": ["code_not_found"], "primary_blocker": "unknown", "unsupported_ops": {}, "unsupported_attrs": {}}
            blocker = "unknown"
            arg_sigs = []

        blocker_time_s[blocker] += tt
        if len(rows) < 20:
            rows.append({
                "func": f"{Path(filename).name}:{lineno}:{funcname}",
                "ncalls": nc,
                "excl_ms": round(tt * 1000, 3),
                "excl_pct": round(100.0 * tt / total_prof_s, 2),
                "incl_ms": round(ct * 1000, 3),
                "has_loop": info["has_loop"],
                "blocker": blocker,
                "unsupported_ops": info["unsupported_ops"],
                "unsupported_attrs": info["unsupported_attrs"],
                "arg_types": arg_sigs,
            })

    # 3. Check compiler-free Epona hits and timing in same process? No, separate worker for clean timing!
    print(json.dumps({
        "workload": name,
        "iters": iters,
        "profiled_wall_ms": round(total_wall_ms, 3),
        "python_time_pct": round(100.0 * py_time_s / total_prof_s, 1),
        "c_ext_time_pct": round(100.0 * c_ext_time_s / total_prof_s, 1),
        "blockers_pct": {k: round(100.0 * v / total_prof_s, 1) for k, v in blocker_time_s.most_common()},
        "top_python_functions": rows[:12],
    }))


def worker_bench(mode: str, name: str):
    import gc
    rt = None
    if mode == "epona":
        sys.path.insert(0, str(ROOT / "src"))
        import epona
        rt = epona.install(enable_zig_jit=False, hot_threshold=4, loop_threshold=2)
    fn, args, iters = build_workload(name)
    gc.collect()
    t0 = time.perf_counter_ns()
    for _ in range(iters):
        fn(*args)
    t1 = time.perf_counter_ns()
    out = {"wall_ms": (t1 - t0) / 1e6}
    if rt is not None:
        st = rt.stats()["tier3"]
        out["hits"] = st["native_hits"]
        out["trig"] = st["compile_triggers"]
        out["rej"] = st["rejected"]
        rt.uninstall()
    print(json.dumps(out))


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--census":
        worker_census(sys.argv[2])
        return
    if len(sys.argv) >= 4 and sys.argv[1] == "--bench":
        worker_bench(sys.argv[2], sys.argv[3])
        return

    eth_py = "/tmp/epona-eth-venv/bin/python"
    apps_py = "/tmp/epona-apps-venv/bin/python"
    script = str(Path(__file__).resolve())

    targets = [
        (eth_py, "ethereum-ape-calldata"),
        (eth_py, "ethereum-web3-codec"),
        (eth_py, "ethereum-eth-abi"),
        (eth_py, "ethereum-rlp"),
        (eth_py, "ethereum-checksum"),
        (eth_py, "ethereum-keccak"),
        (eth_py, "ethereum-sign-recover"),
        (apps_py, "django_template"),
        (apps_py, "sqlalchemy_compile"),
        (apps_py, "jinja2_render"),
        (apps_py, "sympy_expand"),
        (apps_py, "networkx_graph"),
        (apps_py, "black_format"),
        (apps_py, "pygments_highlight"),
        (apps_py, "pyperf_richards"),
        (apps_py, "pyperf_deltablue"),
        (apps_py, "pyperf_nbody"),
        (apps_py, "pyperf_spectral_norm"),
        (apps_py, "pyperf_fannkuch"),
        (apps_py, "pyperf_float"),
        (apps_py, "pyperf_raytrace"),
        (apps_py, "pyperf_meteor_contest"),
    ]

    all_results = []
    agg_blockers = Counter()
    rng = random.Random(101)

    print(f"{'Workload':24s} | {'Stock':>8s} | {'Epona':>8s} | {'Ratio':>6s} | {'Hits':>5s} | {'Py%':>5s} | {'Top Blocker (Py time)':>35s}")
    print("-" * 108)
    for py, name in targets:
        env = dict(os.environ, PYTHONHASHSEED="0")
        env.pop("PYTHONPATH", None)
        census = json.loads(subprocess.check_output([py, script, "--census", name], env=env, text=True))

        stock_ms, epona_ms = [], []
        hits = trig = 0
        for _ in range(3):
            order = ["stock", "epona"]
            rng.shuffle(order)
            for m in order:
                r = json.loads(subprocess.check_output([py, script, "--bench", m, name], env=env, text=True))
                if m == "stock":
                    stock_ms.append(r["wall_ms"])
                else:
                    epona_ms.append(r["wall_ms"])
                    hits = r["hits"]
                    trig = r["trig"]
        sm = statistics.median(stock_ms)
        em = statistics.median(epona_ms)
        census["paired_stock_ms"] = round(sm, 3)
        census["paired_epona_ms"] = round(em, 3)
        census["ratio"] = round(em / sm, 3)
        census["native_hits"] = hits
        census["compile_triggers"] = trig
        all_results.append(census)

        py_blockers = [(k, v) for k, v in census["blockers_pct"].items() if k != "c_builtin_or_extension"]
        top_b = f"{py_blockers[0][0]} ({py_blockers[0][1]}%)" if py_blockers else "C-ext dominated"
        for k, v in census["blockers_pct"].items():
            agg_blockers[k] += v
        print(f"{name:24s} | {sm:7.1f}ms | {em:7.1f}ms | {em/sm:5.3f}x | {hits:5d} | {census['python_time_pct']:4.1f}% | {top_b}")

    print("\n=== AGGREGATE BLOCKER RANKING (sum of % excl time across 22 workloads) ===")
    for k, v in agg_blockers.most_common():
        print(f"  {k:36s}: {v/len(targets):5.1f}% avg")

    out_path = COMP_DIR / "results" / "p0-2-application-census.json"
    out_path.write_text(json.dumps({"workloads": all_results, "avg_blockers_pct": {k: round(v/len(targets), 2) for k, v in agg_blockers.most_common()}}, indent=2))
    print(f"\nSaved full census to {out_path}")


if __name__ == "__main__":
    main()
