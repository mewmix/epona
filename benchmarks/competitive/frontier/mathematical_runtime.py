"""Linux fresh-process companion to the frontier panels. See qualification report."""
import time

START = time.perf_counter()
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("QUAL_ROOT", "/tmp"))
ENGINES = ("stock", "main", "candidate", "adaptive", "ntt", "cinderx", "pypy")
PANELS = {
    "controls": "neg_tiny_scan neg_bigint_prod neg_float_scan prefix_max",
    "partial": "complete unsupported",
    "scan": "prefix_sum groupby_sum fused_filter_map fused_zip_affine range_mins range_sums",
    "pyperf": "richards deltablue nbody json_loads float nqueens spectral_norm django_template",
    "conv": "poly_mul correlate_full sympy_conv_int",
    "ape": "warm_eth_abi_flat warm_eth_abi_nested warm_eth_rlp warm_eth_checksum_keccak ape_full_plugin_discovery ape_trace_convert",
    "portfolio": "test foundry",
}


def child(panel, task, engine):
    os.sched_setaffinity(0, {1})
    import coverage_qualify as coverage
    mode = "epona_cand" if engine in ("main", "candidate", "adaptive", "ntt") else engine
    if panel in ("controls", "scan"):
        return coverage._worker_scanrel(task, mode, False)
    if panel == "pyperf":
        return coverage._worker_pyperf(task, mode, False)
    if panel in ("partial", "conv"):
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            if panel == "partial":
                sys.path.insert(0, str(HERE.parent))
                import partial_pairs
                partial_pairs.worker("off" if mode == "epona_cand" else mode, task)
            else:
                import ntt_e2e_qualify as ntt
                arm = {"epona_cand": "epona", "cinderx": "cinder"}.get(mode, mode)
                size = 4096 if task == "sympy_conv_int" else 2048
                ntt.run_worker("flint_poly" if engine == "flint" else task, size, arm, 3)
        row = json.loads(stream.getvalue())
        if panel == "partial":
            row["warm_ms"] = row["warm_ns"] / 1e6
        return row
    if panel == "ape" and task == "ape_trace_convert":
        return coverage._worker_ape(task, mode, False)
    if panel == "ape":
        import ape_full_and_partial_probe as probe
        probe._teardown = coverage._teardown_runtime
        return probe._worker(task, mode, False)
    if panel == "portfolio":
        sys.path.insert(0, str(Path.cwd()))
        rt = coverage._setup_runtime(mode)
        start = time.perf_counter()
        import ape
        from exercise import exercise
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            os.environ["FRONTIER_RESULT"] = str(path)
            with ape.networks.parse_network_choice("ethereum:local:" + task):
                exercise(ape.project, ape.accounts.test_accounts)
            result = json.loads(path.read_text())
        work = 1000 * (time.perf_counter() - start)
        digest = hashlib.sha256(json.dumps(result["canonical"], sort_keys=True).encode()).hexdigest()
        return dict(work_ms=work, digest=digest, phases=result["phases"], trace=result["trace"],
                    **coverage._teardown_runtime(rt))
    raise ValueError(panel)


def measure(panel, task, engine):
    eth = panel in ("ape", "portfolio")
    minor = 12 if eth or panel == "partial" else 14
    env = dict(os.environ, PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    env["PATH"] = str(ROOT / "wf/bin") + os.pathsep + env["PATH"]
    env.pop("PYTHONPATH", None)
    if engine == "candidate":
        env["PYTHONPATH"] = str(ROOT / f"sm{minor}/lib/python3.{minor}/site-packages")
    elif engine in ("adaptive", "ntt", "main"):
        env["PYTHONPATH"] = str(ROOT / engine / "src")
    venv = "ape" if eth else "pypy" if engine == "pypy" else f"q{minor}"
    args = [ROOT / venv / "bin/python", Path(__file__).resolve(), "worker", panel, task, engine]
    directory = ROOT / "wf/compiled" if panel == "portfolio" else ROOT
    t = time.perf_counter()
    env["PARENT_START"] = str(t)
    result = subprocess.run(args, cwd=directory, env=env, capture_output=True, text=True, timeout=120)
    elapsed = 1000 * (time.perf_counter() - t)
    if result.returncode:
        raise RuntimeError(result.stdout[-800:] + result.stderr[-2000:])
    row = json.loads(result.stdout.strip().splitlines()[-1])
    row.update(engine=engine, task=task, panel=panel, process_ms=elapsed)
    return row


def run(panel, blocks):
    rng = random.Random(20261214)
    for block in range(blocks):
        for task in PANELS[panel].split():
            arms = list(ENGINES)
            if panel in ("ape", "portfolio", "partial"):
                arms = arms[:5]
            if task == "poly_mul":
                arms.append("flint")
            rng.shuffle(arms)
            digests = set()
            for arm in arms:
                row = measure(panel, task, arm)
                print(json.dumps(dict(block=block, **row)), flush=True)
                digests.add(row["digest"])
            if len(digests) != 1:
                raise AssertionError((panel, task, block, digests))


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        row = child(*sys.argv[2:])
        row.update(startup_ms=1000 * (START - float(os.environ["PARENT_START"])),
                   python=sys.version.split()[0], cpu_ms=time.process_time() * 1000,
                   peak_kib=resource.getrusage(0).ru_maxrss)
        print(json.dumps(row))
    else:
        run(sys.argv[1], int(sys.argv[2]))
