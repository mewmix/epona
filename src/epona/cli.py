"""Command-line interface for epona.

Supports:
    epona profile app.py [args...]
    epona analyze app.py [args...]
    epona verify app.py [args...]
    epona run app.py [args...]
    epona lab module:function --args '[1000]'
    epona --auto app.py [args...]
    python -m epona -m some_package [args...]
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import pstats
import runpy
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from epona import AcceleratorRuntime, AccelConfig
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE
from epona.tier3.lifter import LiftError, lift_code_to_ir
from epona.tier3.optimizer import optimize_ir
from epona.tier3.types import TypeKind


def _execute_target(target: str, target_args: list[str], *, as_module: bool) -> None:
    saved_argv = sys.argv[:]
    saved_path = sys.path[:]
    try:
        if as_module:
            sys.argv = [target, *target_args]
            runpy.run_module(target, run_name="__main__", alter_sys=True)
        else:
            script = str(Path(target).resolve())
            script_dir = str(Path(script).parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            sys.argv = [script, *target_args]
            runpy.run_path(script, run_name="__main__")
    finally:
        sys.argv = saved_argv
        sys.path[:] = saved_path


def _cmd_run(target: str, target_args: list[str], *, as_module: bool, args: argparse.Namespace) -> int:
    cfg = AccelConfig(
        enable_tier1=not args.no_tier1,
        enable_tier2=not args.no_tier2,
        enable_tier3=not args.no_tier3,
        hot_threshold=args.hot_threshold,
        loop_threshold=args.loop_threshold,
        enable_disk_cache=not args.no_cache,
        measure_native_time=args.stats,
    )
    rt = AcceleratorRuntime(cfg)
    t0 = time.perf_counter()
    with rt:
        _execute_target(target, target_args, as_module=as_module)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if args.stats or args.json:
        snap = rt.stats()
        snap["wall_ms"] = round(elapsed_ms, 2)
        if args.json:
            print(json.dumps(snap, indent=2))
        else:
            t1, t2, t3 = snap["tier1"], snap["tier2"], snap["tier3"]
            print(
                f"\n[epona] wall={elapsed_ms:.2f} ms | "
                f"tier1_hits={t1['hits']} (fb={t1['fallbacks']}) | "
                f"tier2_hits={t2['hits']} (fb={t2['fallbacks']}) | "
                f"tier3_hits={t3['native_hits']} (fb={t3['guard_fails']}, "
                f"zig={t3['zig_compiled']}, kernels={t3['kernel_matches']}, "
                f"cache={t3['cache_hits']}/{t3['cache_hits'] + t3['cache_misses']}, "
                f"compile={t3['total_compile_ms']:.1f} ms)",
                file=sys.stderr,
            )
    return 0


def _cmd_profile(target: str, target_args: list[str], *, as_module: bool, args: argparse.Namespace) -> int:
    import contextlib

    cfg = AccelConfig(enable_tier1=False, enable_tier2=False, enable_tier3=True, profile_only=True)
    rt = AcceleratorRuntime(cfg)
    prof = cProfile.Profile()
    t0 = time.perf_counter()
    ctx = contextlib.redirect_stdout(io.StringIO()) if args.json else contextlib.nullcontext()
    with ctx, rt:
        prof.enable()
        _execute_target(target, target_args, as_module=as_module)
        prof.disable()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    sio = io.StringIO()
    ps = pstats.Stats(prof, stream=sio).sort_stats("tottime")
    ps.print_stats(20)

    if args.json:
        out = {
            "wall_ms": round(elapsed_ms, 2),
            "core_available": CORE_AVAILABLE,
            "hook_available": HOOK_AVAILABLE,
            "observed_functions": [
                {
                    "name": k,
                    "filename": v["filename"],
                    "lineno": v["lineno"],
                    "arg_types": [list(t) for t in sorted(v["observed_arg_types"])],
                }
                for k, v in rt.telemetry.profiled_functions.items()
            ],
        }
        print(json.dumps(out, indent=2))
    else:
        print(f"=== epona profile ({elapsed_ms:.2f} ms) ===")
        print(sio.getvalue())
        print(f"Observed {len(rt.telemetry.profiled_functions)} hot Python call sites.")
    return 0


def _cmd_analyze(target: str, target_args: list[str], *, as_module: bool, args: argparse.Namespace) -> int:
    import contextlib
    from epona.tier3.pipeline import _kernel_reason, _select_precompiled

    cfg = AccelConfig(
        enable_tier1=False,
        enable_tier2=False,
        enable_tier3=True,
        profile_only=True,
        hot_threshold=2,
    )
    rt = AcceleratorRuntime(cfg)
    ctx = contextlib.redirect_stdout(io.StringIO()) if args.json else contextlib.nullcontext()
    with ctx, rt:
        _execute_target(target, target_args, as_module=as_module)

    type_name_map = {
        "int": TypeKind.I64,
        "float": TypeKind.F64,
        "bool": TypeKind.BOOL,
        "bytes": TypeKind.BYTES,
        "bytearray": TypeKind.BYTEARRAY,
        "str": TypeKind.STR,
        "list": TypeKind.LIST_F64,
        "tuple": TypeKind.TUPLE_F64,
        "NoneType": TypeKind.NONE,
    }
    eligible: list[dict[str, Any]] = []
    ineligible: list[dict[str, Any]] = []

    for key, info in rt.telemetry.profiled_functions.items():
        code = info["code"]
        fg = info["globals"] if isinstance(info["globals"], dict) else {}
        sig_samples = sorted(info["observed_arg_types"])
        if not sig_samples:
            continue
        sig = sig_samples[0]
        mapped = tuple(type_name_map.get(name, TypeKind.UNKNOWN) for name in sig)
        try:
            ir = lift_code_to_ir(code, mapped, f_globals=fg)
            optimize_ir(ir)
            matched = _select_precompiled(ir, allow_kernel=not code.co_freevars, try_evolution=False)
            eligible.append(
                {
                    "function": key,
                    "arg_types": list(sig),
                    "return_type": ir.return_type.value,
                    "dispatch_mode": f"precompiled:{matched[0]}" if matched else "runtime-admission",
                    "reason": _kernel_reason(matched[0]) if matched else "Backend eligibility is checked at runtime",
                    "optimizations": list(ir.optimizations_applied),
                    "gil_free": ir.can_release_gil,
                }
            )
        except LiftError as err:
            ineligible.append({"function": key, "arg_types": list(sig), "reason": str(err)})

    if args.json:
        print(json.dumps({"eligible": eligible, "ineligible": ineligible}, indent=2))
    else:
        print(f"=== epona analyze: {len(eligible)} eligible, {len(ineligible)} ineligible ===")
        for item in eligible:
            print(f"  [ELIGIBLE]   {item['function']}({', '.join(item['arg_types'])}) -> {item['return_type']}  "
                  f"backend={item['dispatch_mode']}  opts={item['optimizations']}")
        for item in ineligible[:20]:
            print(f"  [INELIGIBLE] {item['function']}({', '.join(item['arg_types'])}): {item['reason']}")
    return 0


def _cmd_verify(target: str, target_args: list[str], *, as_module: bool, args: argparse.Namespace) -> int:
    """Run target in isolated stock CPython vs epona subprocesses and verify identical outputs & exit code."""
    base_cmd = [sys.executable]
    stock_cmd = [*base_cmd, "-m", target, *target_args] if as_module else [*base_cmd, target, *target_args]
    accel_cmd = (
        [*base_cmd, "-m", "epona", "run", "-m", target, *target_args]
        if as_module
        else [*base_cmd, "-m", "epona", "run", target, *target_args]
    )

    t0 = time.perf_counter()
    p_stock = subprocess.run(stock_cmd, capture_output=True, text=True)
    stock_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    p_accel = subprocess.run(accel_cmd, capture_output=True, text=True)
    accel_ms = (time.perf_counter() - t1) * 1000.0

    matched = (p_stock.returncode == p_accel.returncode) and (p_stock.stdout == p_accel.stdout)
    report = {
        "parity_passed": matched,
        "stock_returncode": p_stock.returncode,
        "accel_returncode": p_accel.returncode,
        "stock_wall_ms": round(stock_ms, 2),
        "accel_wall_ms": round(accel_ms, 2),
        "speedup": round(stock_ms / accel_ms, 3) if accel_ms > 0 else 0.0,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if matched else "FAIL"
        print(
            f"[epona verify] {status} | stock={stock_ms:.2f} ms vs epona={accel_ms:.2f} ms "
            f"({report['speedup']:.2f}x) | rc={p_stock.returncode}/{p_accel.returncode}"
        )
        if not matched:
            print("--- STOCK STDOUT ---\n" + p_stock.stdout[:500])
            print("--- ACCEL STDOUT ---\n" + p_accel.stdout[:500])
            if p_accel.stderr:
                print("--- ACCEL STDERR ---\n" + p_accel.stderr[:500])
    return 0 if matched else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Support shorthand: `epona --auto app.py ...` and `python -m epona -m pkg ...`
    if argv and argv[0] == "--auto":
        argv = ["run", *argv[1:]]
    elif argv and argv[0] == "-m":
        argv = ["run", *argv]
    elif argv and argv[0] not in ("run", "profile", "analyze", "verify", "lab", "-h", "--help"):
        if not argv[0].startswith("-"):
            argv = ["run", *argv]

    parser = argparse.ArgumentParser(
        prog="epona",
        description="Generalized transparent Zig acceleration runtime for CPython.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    if not argv or argv[0] in ("lab", "-h", "--help"):
        from epona import lab

        lab.add_arguments(sub.add_parser("lab", help="Compare and inspect a single Python operation"))

    for cmd_name in ("run", "profile", "analyze", "verify"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("-m", "--module", action="store_true", help="Execute target as a Python module.")
        sp.add_argument("--json", action="store_true", help="Emit JSON report.")
        sp.add_argument("--stats", action="store_true", help="Print acceleration telemetry summary.")
        sp.add_argument("--no-tier1", action="store_true", help="Disable Tier 1 native kernel substitution.")
        sp.add_argument("--no-tier2", action="store_true", help="Disable Tier 2 runtime schema specialization.")
        sp.add_argument("--no-tier3", action="store_true", help="Disable Tier 3 automatic hot-path compilation.")
        sp.add_argument("--no-cache", action="store_true", help="Disable Tier 3 disk compilation cache.")
        sp.add_argument("--hot-threshold", type=int, default=16, help="Tier 3 call count threshold.")
        sp.add_argument("--loop-threshold", type=int, default=2, help="Tier 3 loop function call threshold.")
        sp.add_argument("target", help="Python script path or module name (with -m).")
        sp.add_argument("target_args", nargs=argparse.REMAINDER, help="Arguments passed to target.")

    parsed = parser.parse_args(argv)
    if parsed.command == "lab":
        try:
            return lab.run(parsed)
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            parser.error(str(exc))
    if parsed.command == "run":
        return _cmd_run(parsed.target, parsed.target_args, as_module=parsed.module, args=parsed)
    if parsed.command == "profile":
        return _cmd_profile(parsed.target, parsed.target_args, as_module=parsed.module, args=parsed)
    if parsed.command == "analyze":
        return _cmd_analyze(parsed.target, parsed.target_args, as_module=parsed.module, args=parsed)
    if parsed.command == "verify":
        return _cmd_verify(parsed.target, parsed.target_args, as_module=parsed.module, args=parsed)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
