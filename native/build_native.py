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
    exe_name = "zig.exe" if sys.platform == "win32" else "zig"
    spec = importlib.util.find_spec("ziglang")
    if spec and spec.origin:
        candidate = Path(spec.origin).with_name(exe_name)
        if candidate.exists():
            return str(candidate)
    # Also check sibling venv python if running from another interpreter
    venv_root = ROOT / ".venv"
    if venv_root.exists():
        for p in venv_root.rglob(f"ziglang/{exe_name}"):
            return str(p)
    raise RuntimeError(
        "Zig compiler not found. Install `ziglang==0.14.1` or set ZIG=/path/to/zig."
    )


def _atomic_publish(src: Path, dst: Path) -> None:
    stage = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    shutil.copy2(src, stage)
    os.replace(stage, dst)


def _find_windows_python_libs() -> tuple[Path, Path]:
    py_major, py_minor = sys.version_info[:2]
    candidates = [
        Path(sys.base_prefix) / "libs",
        Path(sys.prefix) / "libs",
    ]
    if libdir := sysconfig.get_config_var("LIBDIR"):
        candidates.append(Path(libdir))
    ver_name = f"python{py_major}{py_minor}.lib"
    ver_lib: Path | None = None
    abi3_lib: Path | None = None
    for d in candidates:
        if (d / ver_name).is_file() and ver_lib is None:
            ver_lib = d / ver_name
        if (d / "python3.lib").is_file() and abi3_lib is None:
            abi3_lib = d / "python3.lib"
    if ver_lib is None:
        raise RuntimeError(
            f"Could not find {ver_name} in {[str(c) for c in candidates]}. "
            "Install standard CPython with development libraries."
        )
    return (abi3_lib or ver_lib), ver_lib


def _build_windows(
    *,
    zig: str,
    build_dir: Path,
    output_dir: Path,
    env: dict[str, str],
    include_dir: str,
    build_hook: bool,
) -> list[Path]:
    from setuptools._distutils.ccompiler import new_compiler

    plat = sysconfig.get_platform().lower()
    win_arch = "aarch64" if "arm64" in plat else "x86_64"
    zig_target = f"{win_arch}-windows-msvc"
    abi3_lib, ver_lib = _find_windows_python_libs()
    include = "-I" + include_dir
    built: list[Path] = []

    # 1. Compile Zig core object (abi3-compatible, MSVC COFF ABI)
    core_obj = build_dir / "epona_core.obj"
    subprocess.run(
        [
            zig,
            "build-obj",
            str(NATIVE_DIR / "core_entry.zig"),
            "-O",
            "ReleaseFast",
            "-mcpu=baseline",
            "-target",
            zig_target,
            # MSVC links this object directly and does not supply Zig's wide
            # integer division/remainder helpers.
            "-fcompiler-rt",
            "-lc",
            include,
            f"-femit-bin={core_obj}",
        ],
        cwd=build_dir,
        env=env,
        check=True,
    )

    compiler = new_compiler(compiler="msvc")
    compiler.initialize()

    # Compile module_core.c with native MSVC C11 and link with Zig core_obj.
    # /FORCE:MULTIPLE deduplicates MSVC weak CRT symbols (e.g. _Avx2WmemEnabledWeakValue)
    # emitted by Zig's @cImport alongside MSVC headers.
    core_c_objs = compiler.compile(
        [str(NATIVE_DIR / "module_core.c")],
        output_dir=str(build_dir / "obj_core"),
        include_dirs=[include_dir],
        extra_preargs=["/O2", "/std:c11"],
    )
    core_pyd_tmp = build_dir / "_epona_core.pyd"
    compiler.link_shared_object(
        [*core_c_objs, str(core_obj)],
        output_filename=str(core_pyd_tmp),
        library_dirs=[str(abi3_lib.parent)],
        extra_postargs=[
            str(abi3_lib),
            "ntdll.lib",
            "kernel32.lib",
            "advapi32.lib",
            "/FORCE:MULTIPLE",
            "/EXPORT:PyInit__epona_core",
        ],
    )
    core_dst = output_dir / "_epona_core.pyd"
    _atomic_publish(core_pyd_tmp, core_dst)
    built.append(core_dst)
    print(f"Built {core_dst}")

    # 2. CPython 3.11-3.15 GIL-enabled PEP 523 eval-frame hook + watchers extension
    is_free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if build_hook and (3, 11) <= sys.version_info[:2] < (3, 16) and not is_free_threaded:
        ext_suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".pyd"
        hook_c_objs = compiler.compile(
            [str(NATIVE_DIR / "eval_hook.c")],
            output_dir=str(build_dir / "obj_hook"),
            include_dirs=[include_dir],
            extra_preargs=["/O2", "/std:c11"],
        )
        hook_c_objs += compiler.compile(
            [str(NATIVE_DIR / name) for name in ("vendor/simdjson/simdjson.cpp", "json_bridge.cpp")],
            output_dir=str(build_dir / "obj_cpp"), include_dirs=[include_dir],
            extra_preargs=["/O2", "/std:c++17", "/EHsc", "/DSIMDJSON_EXCEPTIONS=0", "/bigobj"],
        )
        hook_pyd_tmp = build_dir / f"_epona_hook{ext_suffix}"
        compiler.link_shared_object(
            hook_c_objs,
            output_filename=str(hook_pyd_tmp),
            library_dirs=[str(ver_lib.parent)],
            extra_postargs=[
                str(ver_lib),
                "kernel32.lib",
                "/EXPORT:PyInit__epona_hook",
            ],
        )
        hook_dst = output_dir / f"_epona_hook{ext_suffix}"
        _atomic_publish(hook_pyd_tmp, hook_dst)
        built.append(hook_dst)
        print(f"Built {hook_dst}")

    return built


def build_all(*, build_hook: bool = True, output_dir: Path = PKG_DIR) -> list[Path]:
    if sys.version_info < (3, 11) or sys.implementation.name != "cpython":
        raise RuntimeError("epona native extensions require CPython 3.11+.")

    if sys.platform not in ("linux", "darwin", "win32"):
        raise RuntimeError(f"Unsupported platform for native build: {sys.platform}")
    zig = find_zig()
    build_dir = ROOT / "build" / "native"
    build_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    include_dir = sysconfig.get_path("include")
    env = dict(os.environ)
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(build_dir / "zig-cache"))

    if sys.platform == "win32":
        return _build_windows(
            zig=zig,
            build_dir=build_dir,
            output_dir=output_dir,
            env=env,
            include_dir=include_dir,
            build_hook=build_hook,
        )

    include = "-I" + include_dir
    target: list[str] = []
    deployment_flags: list[str] = []
    if sys.platform == "darwin":
        if not env.get("SDKROOT"):
            env["SDKROOT"] = subprocess.check_output(
                ["xcrun", "--show-sdk-path"], text=True
            ).strip()
        if minimum := env.get("MACOSX_DEPLOYMENT_TARGET") or sysconfig.get_config_var("MACOSX_DEPLOYMENT_TARGET"):
            # Resolve one minimum for Zig, C, C++ and the final link. In
            # particular, standalone clang++ must not default to the host SDK.
            env["MACOSX_DEPLOYMENT_TARGET"] = minimum
            target = ["-target", f"native-macos.{minimum}"]
            deployment_flags = [f"-mmacosx-version-min={minimum}"]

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
            *deployment_flags,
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
    _atomic_publish(core_so_tmp, core_dst)
    built.append(core_dst)
    print(f"Built {core_dst}")

    # 2. CPython 3.11-3.15 GIL-enabled PEP 523 eval-frame hook + watchers extension
    is_free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if build_hook and (3, 11) <= sys.version_info[:2] < (3, 16) and not is_free_threaded:
        ext_suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".so"
        cpp_objects = []
        cxx = shlex.split(env.get("CXX") or sysconfig.get_config_var("CXX") or "c++")
        if not shutil.which(cxx[0]):
            cxx = ["c++"]
        for name in ("vendor/simdjson/simdjson.cpp", "json_bridge.cpp"):
            obj = build_dir / (Path(name).stem + ".o")
            subprocess.run([*cxx, *deployment_flags, "-std=c++17", "-DSIMDJSON_EXCEPTIONS=0", "-O3",
                            "-fvisibility=hidden", "-fPIC", include, "-c", str(NATIVE_DIR / name),
                            "-o", str(obj)], env=env, check=True)
            cpp_objects.append(str(obj))
        hook_so_tmp = build_dir / f"_epona_hook{ext_suffix}"
        subprocess.run(
            [
                *linker,
                *deployment_flags,
                "-O3",
                "-fPIC",
                include,
                str(NATIVE_DIR / "eval_hook.c"),
                *cpp_objects, "-lc++" if sys.platform == "darwin" else "-lstdc++",
                *(["-ldl", "-lm"] if sys.platform == "linux" else []),
                "-o",
                str(hook_so_tmp),
            ],
            cwd=build_dir,
            env=env,
            check=True,
        )
        hook_dst = output_dir / f"_epona_hook{ext_suffix}"
        _atomic_publish(hook_so_tmp, hook_dst)
        built.append(hook_dst)
        print(f"Built {hook_dst}")

    return built


if __name__ == "__main__":
    build_all()
