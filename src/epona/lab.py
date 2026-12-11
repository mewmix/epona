"""Isolated operation-level timing and inspection for Epona's CLI."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from types import FunctionType


def _load_target(target):
    source, separator, name = target.rpartition(":")
    if not separator or not source or not all(part.isidentifier() for part in name.split(".")):
        raise ValueError("target must be a Python module or file followed by :function")
    if source.endswith(".py") or Path(source).is_file():
        path = Path(source).resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        spec = importlib.util.spec_from_file_location("_epona_lab_subject", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        sys.path.insert(0, str(path.parent))
        spec.loader.exec_module(module)
    else:
        module = importlib.import_module(source)
    fn = module
    for part in name.split("."):
        fn = getattr(fn, part)
    if not isinstance(fn, FunctionType):
        raise TypeError("target must be a Python function")
    return module, fn


def _digest(value):
    return hashlib.sha256(repr(value).encode("utf-8", "surrogatepass")).hexdigest()


def _opcode_counters():
    import ctypes
    from epona.native_loader import core

    try:
        return (ctypes.c_uint64 * 256).in_dll(ctypes.CDLL(core.__file__), "za_vm_profile_ops")
    except (AttributeError, OSError, ValueError):
        raise RuntimeError("dynamic VM counts require an instruction-counting core build") from None


def _worker(request):
    module, fn = _load_target(request["target"])
    factory = request["factory"]
    operands = getattr(module, factory)() if factory else request["operands"]
    if not isinstance(operands, (list, tuple)):
        raise TypeError("operation arguments must be a list or tuple")
    operands = tuple(operands)

    mode = request["mode"]
    manager = contextlib.nullcontext()
    if mode != "stock":
        import epona

        config = epona.AccelConfig(
            enable_zig_jit=request["jit"], enable_disk_cache=False,
            enable_scalar_evolution="scalar-evolution" in request["features"],
            enable_prepared_sequences="prepared-sequences" in request["features"],
            enable_decimal_json="decimal-json" in request["features"],
            cache_dir=request["cache"],
        )
        manager = epona.AcceleratorRuntime(config)
        if not (epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE):
            raise RuntimeError("accelerated measurement requires the native core and hook")

    with manager as runtime:
        if mode == "inspect":
            import dis

            return {
                "bytecode": dis.Bytecode(fn).dis(),
                "analysis": runtime.tier3.analyze_callable(fn, operands, inspect_vm=True),
            }

        wall_start = time.perf_counter_ns()
        result = fn(*operands)
        first_ns = time.perf_counter_ns() - wall_start
        first_digest = _digest(result)
        warmup_start = time.perf_counter_ns()
        for _ in range(request["warmup"]):
            result = fn(*operands)
        warmup_ns = time.perf_counter_ns() - warmup_start
        if mode == "count":
            from epona.tier3 import vm_compiler

            counters = _opcode_counters()
            before = tuple(counters)
            result = fn(*operands)
            names = {v: k[3:] for k, v in vars(vm_compiler).items() if k.startswith("OP_")}
            counts = {names.get(i, str(i)): curr - prev
                      for i, (prev, curr) in enumerate(zip(before, counters)) if curr != prev}
            return {"dynamic_instructions": sum(counts.values()), "dynamic_opcodes": counts,
                    "digest": _digest(result)}

        code = getattr(fn, "__code__", None)
        before = (epona.hook.code_stats(code) or {}) if runtime and code else {}
        count = request["calls"]
        cpu_start = time.process_time_ns()
        wall_start = time.perf_counter_ns()
        for _ in range(count):
            result = fn(*operands)
        warm_ns = time.perf_counter_ns() - wall_start
        cpu_ns = time.process_time_ns() - cpu_start
        report = {
            "mode": mode, "calls": count, "first_ns": first_ns, "warmup_ns": warmup_ns,
            "warm_ns_per_call": warm_ns / count, "warm_cpu_ns_per_call": cpu_ns / count,
            "first_digest": first_digest, "last_digest": _digest(result),
        }
        if runtime:
            after = (epona.hook.code_stats(code) or {}) if code else {}
            qualname = f"{fn.__module__}.{fn.__qualname__}" if code else None
            stats = runtime.stats()
            report["warm_native_hits"] = after.get("hits", 0) - before.get("hits", 0)
            report["warm_guard_fails"] = after.get("guard_fails", 0) - before.get("guard_fails", 0)
            report["target_specializations"] = [r for r in stats["tier3"]["functions"] if r["qualname"] == qualname]
            report["tier2_json_decimal"] = stats["tier2"].get("json_decimal", {})
            report["fast_kernel_matches"] = stats["tier3"]["fast_kernel_matches"]
        return report


def _run(request, *, pythonpath=None, timeout):
    env = dict(os.environ, PYTHONHASHSEED="0")
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    start = time.perf_counter_ns()
    completed = subprocess.run([sys.executable, __file__, json.dumps(request)], env=env,
                               capture_output=True, text=True, timeout=timeout)
    elapsed = time.perf_counter_ns() - start
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or f"lab worker exited {completed.returncode}")
    result = json.loads(completed.stdout.splitlines()[-1])
    result["process_ns"] = elapsed
    return result


def _disassemble(records, timeout):
    from shutil import which

    artifact = next((r["native_artifact"] for r in records if r.get("native_artifact")), None)
    objdump = which("objdump") or which("llvm-objdump")
    if artifact is None or not objdump:
        return {"available": False, "reason": "A generated native artifact and objdump are required"}
    symbol_flag = "--disassemble-symbols=epona_entry" if "llvm-objdump" in Path(objdump).name else "--disassemble=epona_entry"
    result = subprocess.run([objdump, symbol_flag, "-d", artifact], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        return {"available": False, "reason": result.stderr.strip()}
    return {"available": True, "text": result.stdout}


def add_arguments(parser):
    parser.add_argument("target", help="Python file or module followed by :function")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--args", default="[]", help="JSON array of operation arguments")
    inputs.add_argument("--args-factory", help="Function in the target module returning positional arguments")
    parser.add_argument("--calls", type=int, default=200, help="Warm calls per process")
    parser.add_argument("--warmup", type=int, default=16, help="Warmup calls after the first call")
    parser.add_argument("--blocks", type=int, default=3, help="Fresh stock and accelerated process pairs")
    parser.add_argument("--timeout", type=float, default=60, help="Timeout in seconds per worker")
    parser.add_argument("--zig-jit", action="store_true", help="Allow Zig compilation in accelerated workers")
    parser.add_argument("--experimental", action="append", default=[],
                        choices=("scalar-evolution", "prepared-sequences", "decimal-json"))
    parser.add_argument("--vm-counter-root", help="Separate source root containing an instruction-counting native build")
    parser.add_argument("--disassemble", action="store_true", help="Disassemble an available JIT artifact")
    parser.add_argument("--json", action="store_true", help="Emit timing, counters and inspection as JSON")


def run(args):
    if min(args.calls, args.blocks, args.timeout) <= 0 or args.warmup < 0:
        raise ValueError("calls, blocks and timeout must be positive and warmup must be nonnegative")
    operands = json.loads(args.args)
    if not isinstance(operands, list):
        raise ValueError("--args requires a JSON array")
    report = {"target": args.target, "samples": []}
    with tempfile.TemporaryDirectory(prefix="epona-lab-") as work:
        request = {"target": args.target, "factory": args.args_factory, "operands": operands,
                   "jit": args.zig_jit, "features": args.experimental, "warmup": args.warmup, "calls": args.calls}
        for block in range(args.blocks):
            order = ("stock", "accelerated") if block % 2 == 0 else ("accelerated", "stock")
            for mode in order:
                sample = _run(dict(request, mode=mode, cache=str(Path(work, f"{block}-{mode}"))), timeout=args.timeout)
                report["samples"].append(dict(sample, block=block))
        report.update(_run(dict(request, mode="inspect", cache=work), timeout=args.timeout))
        if args.vm_counter_root:
            root = str(Path(args.vm_counter_root).resolve())
            report["vm_dynamic"] = _run(dict(request, mode="count", cache=work), pythonpath=root, timeout=args.timeout)
        if args.disassemble:
            records = [r for s in report["samples"] for r in s.get("target_specializations", ())]
            report["disassembly"] = _disassemble(records, args.timeout)

    samples = report["samples"]
    report["parity"] = all(len({s[field] for s in samples}) == 1 for field in ("first_digest", "last_digest"))
    if "vm_dynamic" in report:
        report["parity"] = report["parity"] and report["vm_dynamic"]["digest"] == samples[0]["last_digest"]
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for mode in ("stock", "accelerated"):
            rows = [s for s in samples if s["mode"] == mode]
            first = statistics.median(s["first_ns"] for s in rows)
            warm = statistics.median(s["warm_ns_per_call"] for s in rows)
            print(f"{mode:11s} {first:12.0f} ns first call  {warm:12.1f} ns per warm call")
        print(f"Result digest parity {'PASS' if report['parity'] else 'FAIL'}")
        print("\nPython bytecode\n" + report["bytecode"])
        for key in ("analysis", "vm_dynamic", "disassembly"):
            if key in report:
                print(json.dumps(report[key], indent=2))
        for sample in samples:
            if sample["mode"] == "accelerated":
                print(f"Block {sample['block']} recorded {sample['warm_native_hits']} native hits "
                      f"and {sample['warm_guard_fails']} guard failures during warm calls")
                for record in sample["target_specializations"]:
                    print(f"  {record['tier']} in {record['compile_ms']:.2f} ms. {record['reason']}")
    return 0 if report["parity"] else 1


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):
        payload = _worker(json.loads(sys.argv[1]))
    print(json.dumps(payload))
