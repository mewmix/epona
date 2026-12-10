"""Checkpoint 6B paired fresh-process real-world application benchmark.

Measures stock CPython vs compiler-free Epona across 8 unchanged application
workloads (NetworkX, Jinja2 pre/post-install, Django, SQLAlchemy, SymPy,
Black, Pygments) in fresh interleaved subprocesses with exact output parity.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS_PATH = Path(__file__).resolve().parent / "results" / "p6-real-apps.json"

WORKLOADS = [
    "networkx_graph",
    "jinja2_render",
    "jinja2_render_post",
    "django_template",
    "sqlalchemy_compile",
    "sympy_expand",
    "black_format",
    "pygments_highlight",
]

WORKER_CODE = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])
from app_census import build_workload

wname = sys.argv[3]
mode = sys.argv[4]

def build_jinja2_post():
    import jinja2
    env = jinja2.Environment(autoescape=True)
    tpl = env.from_string(
        "<table>{% for row in table %}<tr>"
        "{% for col in row %}<td>{{ col }}</td>{% endfor %}"
        "</tr>{% endfor %}</table>"
    )
    table = [[f"cell-{r}-{c}&<>" for c in range(12)] for r in range(100)]
    return tpl.render, ({"table": table},), 40

if mode == "stock":
    fn, args, iters = build_jinja2_post() if wname == "jinja2_render_post" else build_workload(wname)
    out = fn(*args)  # 1 warmup
    t0 = time.perf_counter()
    for _ in range(iters):
        out = fn(*args)
    dt = (time.perf_counter() - t0) * 1000.0
    print(json.dumps({"ms": dt, "digest": repr(out)[:120], "t1_hits": 0, "t3_hits": 0, "t1_fb": 0}))
else:
    import epona
    if wname == "jinja2_render_post":
        with epona.install(enable_zig_jit=False) as rt:
            fn, args, iters = build_jinja2_post()
            out = fn(*args)
            t0 = time.perf_counter()
            for _ in range(iters):
                out = fn(*args)
            dt = (time.perf_counter() - t0) * 1000.0
            st = rt.stats()
    else:
        fn, args, iters = build_workload(wname)
        with epona.install(enable_zig_jit=False) as rt:
            out = fn(*args)
            t0 = time.perf_counter()
            for _ in range(iters):
                out = fn(*args)
            dt = (time.perf_counter() - t0) * 1000.0
            st = rt.stats()
    print(json.dumps({
        "ms": dt,
        "digest": repr(out)[:120],
        "t1_hits": st["tier1"]["hits"],
        "t3_hits": st["tier3"]["native_hits"],
        "t1_fb": st["tier1"]["fallbacks"],
    }))
"""


def run_worker(python_exe: str, wname: str, mode: str) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    res = subprocess.run(
        [python_exe, "-c", WORKER_CODE, str(ROOT / "src"), str(Path(__file__).resolve().parent), wname, mode],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(res.stdout.strip().splitlines()[-1])


def main() -> None:
    python_exe = sys.executable
    rounds = 7
    out: dict = {"python": sys.version, "rounds": rounds, "workloads": {}}
    for w in WORKLOADS:
        stock_s = []
        ep_s = []
        dig_s = None
        last_ep = None
        for r in range(rounds):
            order = ("stock", "epona") if (r % 2 == 0) else ("epona", "stock")
            for mode in order:
                d = run_worker(python_exe, w, mode)
                if mode == "stock":
                    stock_s.append(d["ms"])
                    if dig_s is None:
                        dig_s = d["digest"]
                    else:
                        assert d["digest"] == dig_s
                else:
                    ep_s.append(d["ms"])
                    last_ep = d
                    if dig_s is not None:
                        assert d["digest"] == dig_s, f"Parity mismatch on {w}"
        sm = statistics.median(stock_s)
        em = statistics.median(ep_s)
        sp = sm / em
        out["workloads"][w] = {
            "stock_ms": round(sm, 3),
            "epona_cf_ms": round(em, 3),
            "speedup": round(sp, 2),
            "t1_hits": last_ep["t1_hits"],
            "t3_hits": last_ep["t3_hits"],
            "t1_fallbacks": last_ep["t1_fb"],
            "stock_samples_ms": [round(x, 3) for x in stock_s],
            "epona_samples_ms": [round(x, 3) for x in ep_s],
        }
        print(
            f"{w:22s} stock={sm:7.2f}ms  epona={em:7.2f}ms  speedup={sp:6.2f}x  "
            f"t1={last_ep['t1_hits']} t3={last_ep['t3_hits']} fb={last_ep['t1_fb']}",
            flush=True,
        )
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {RESULTS_PATH}")


if __name__ == "__main__":
    main()
