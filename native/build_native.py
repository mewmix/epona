"""Build native Zig + C extensions for epona.

Builds:
  1. `_epona_core.abi3.so` — Portable CPython 3.11+ Limited API core runtime
     (SIMD primitives, Tier 1 precompiled kernels, Tier 2 recursive schema engine,
     GIL-free thread pool, provenance types, lazy proxies, zero-copy buffer ops).
  2. `_epona_hook<EXT_SUFFIX>` — Optional CPython 3.12 PEP 523 eval-frame hook,
     code-extra metadata, PyDict/PyType watchers, and native PIC dispatch.
"""

from __future__ import annotations

import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = ROOT / "native"
PKG_DIR = ROOT / "src" / "epona"


def find_zig() -> str:
    zig = os.environ.get("ZIG") or shutil.which("zig")
    if zig:
        return zig
    spec = importlib.util.find_spec("ziglang")
    if spec and spec.origin:
        candidate = Path(spec.origin).with_name("zig")
        if candidate.exists():
            return str(candidate)
    # Also check sibling venv python if running from another interpreter
    venv_zig = ROOT / ".venv" / "lib"
    if venv_zig.exists():
        for p in venv_zig.rglob("ziglang/zig"):
            return str(p)
    raise RuntimeError(
        "Zig compiler not found. Install `ziglang==0.14.1` or set ZIG=/path/to/zig."
    )


def build_all(*, build_hook: bool = True, output_dir: Path = PKG_DIR) -> list[Path]:
    if sys.version_info < (3, 11) or sys.implementation.name != "cpython":
        raise RuntimeError("epona native extensions require CPython 3.11+.")

    if sys.platform not in ('linux', 'darwin'):
        raise RuntimeError('Native build currently supports Linux and macOS only.')
    zig = find_zig()
    build_dir = ROOT / "build" / "native"
    build_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    include = "-I" + sysconfig.get_path("include")
    env = dict(os.environ)
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(build_dir / "zig-cache"))

    target: list[str] = []
    if sys.platform == "darwin":
        if not env.get("SDKROOT"):
            env["SDKROOT"] = subprocess.check_output(
                ["xcrun", "--show-sdk-path"], text=True
            ).strip()
        if minimum := env.get("MACOSX_DEPLOYMENT_TARGET") or sysconfig.get_config_var("MACOSX_DEPLOYMENT_TARGET"):
            target = ["-target", f"native-macos.{minimum}"]

    linker = shlex.split(sysconfig.get_config_var("LDSHARED") or "gcc -shared")
    built: list[Path] = []

    # 1. Compile Zig core object (abi3-compatible)
    core_obj = build_dir / "epona_core.o"
    subprocess.run(
        [
            zig,
            "build-obj",
            str(NATIVE_DIR / "core_entry.zig"),
            "-O",
            "ReleaseFast",
            "-fPIC",
            "-mcpu=baseline",
            "-lc",
            *target,
            include,
            f"-femit-bin={core_obj}",
        ],
        cwd=build_dir,
        env=env,
        check=True,
    )

    core_so_tmp = build_dir / "_epona_core.abi3.so"
    subprocess.run(
        [
            *linker,
            "-O3",
            "-pthread",
            "-fPIC",
            include,
            str(NATIVE_DIR / "module_core.c"),
            str(core_obj),
            "-o",
            str(core_so_tmp),
        ],
        cwd=build_dir,
        env=env,
        check=True,
    )
    core_dst = output_dir / "_epona_core.abi3.so"
    core_stage = output_dir / f"._epona_core.abi3.so.tmp.{os.getpid()}"
    shutil.copy2(core_so_tmp, core_stage)
    os.replace(core_stage, core_dst)
    built.append(core_dst)
    print(f"Built {core_dst}")

    # 2. CPython 3.11-3.15 GIL-enabled PEP 523 eval-frame hook + watchers extension
    is_free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if build_hook and (3, 11) <= sys.version_info[:2] < (3, 16) and not is_free_threaded:
        ext_suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".so"
        hook_so_tmp = build_dir / f"_epona_hook{ext_suffix}"
        subprocess.run(
            [
                *linker,
                "-O3",
                "-fPIC",
                include,
                str(NATIVE_DIR / "eval_hook.c"),
                *(["-ldl"] if sys.platform == "linux" else []),
                "-o",
                str(hook_so_tmp),
            ],
            cwd=build_dir,
            env=env,
            check=True,
        )
        hook_dst = output_dir / f"_epona_hook{ext_suffix}"
        hook_stage = output_dir / f"._epona_hook{ext_suffix}.tmp.{os.getpid()}"
        shutil.copy2(hook_so_tmp, hook_stage)
        os.replace(hook_stage, hook_dst)
        built.append(hook_dst)
        print(f"Built {hook_dst}")

    return built


if __name__ == "__main__":
    build_all()
