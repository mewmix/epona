"""Content-addressed Zig JIT compiler & bounded disk cache for Tier 3."""

from __future__ import annotations

import builtins
import fcntl
import hashlib
import json
import marshal
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from zigaccel.config import AccelConfig


@dataclass(frozen=True)
class CompileResult:
    so_path: Path
    cache_key: str
    cache_hit: bool
    compile_ms: float
    zig_source: str


def find_zig_executable() -> str | None:
    zig = os.environ.get("ZIG") or shutil.which("zig")
    if zig:
        return zig
    spec = importlib.util.find_spec("ziglang")
    if spec and spec.origin:
        cand = Path(spec.origin).with_name("zig")
        if cand.exists():
            return str(cand)
    return None


class ZigNativeCompiler:
    """Compiles generated Zig source to a shared library with bounded content-addressed caching."""

    def __init__(self, config: AccelConfig) -> None:
        self.config = config
        self._zig: str | None = None
        self._zig_probed: bool = False
        self._zig_version: str | None = None
        self._cache_dir = config.cache_dir / "v2"
        self._zig_global_cache = config.cache_dir / "zig-global-cache"
        self._dirs_ready = False
        self._compiled_count = 0

    def _ensure_zig(self) -> str | None:
        if not self._zig_probed:
            self._zig = find_zig_executable()
            self._zig_probed = True
        return self._zig

    @property
    def available(self) -> bool:
        return self._ensure_zig() is not None

    def _get_zig_version(self) -> str:
        if self._zig_version is not None:
            return self._zig_version
        zig = self._ensure_zig()
        if not zig:
            self._zig_version = "none"
            return self._zig_version
        try:
            self._zig_version = subprocess.check_output([zig, "version"], text=True, timeout=5).strip()
        except Exception:
            self._zig_version = "unknown"
        return self._zig_version

    def _ensure_dirs(self) -> None:
        if not self._dirs_ready:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            self._zig_global_cache.mkdir(parents=True, exist_ok=True)
            self._dirs_ready = True

    def _cache_key(self, zig_source: str) -> str:
        h = hashlib.sha256()
        h.update(zig_source.encode("utf-8"))
        h.update(f"|py={sys.version_info[:2]}|zig={self._get_zig_version()}|arch={platform.machine()}|{sys.platform}".encode())
        return h.hexdigest()[:24]

    def manifest_path(self, code, arg_types, namespace, builtin_namespace):
        """Only prewarm code whose complete environment is cheap to identify."""
        if (not self.config.enable_disk_cache or not self.config.enable_zig_jit
                or os.environ.get("ZIG") or code.co_freevars
                or type(namespace) is not dict or type(builtin_namespace) is not dict):
            return None
        bindings = []
        for name in code.co_names:
            if name in namespace:
                value = namespace[name]
                if type(value) not in (bool, int, float):
                    return None
                bindings.append((name, type(value).__name__, value))
            else:
                value = builtin_namespace.get(name)
                if (value is None or value is not getattr(builtins, name, None)
                        or getattr(value, "__module__", None) != "builtins"
                        or getattr(value, "__name__", None) != name):
                    return None
                bindings.append((name, "builtin"))
        # Bump the format when changing the lifter, optimizer, codegen or native ABI.
        identity = ("manifest-2", code.co_code, code.co_consts, code.co_names,
                    code.co_varnames, code.co_flags, code.co_argcount, code.co_kwonlyargcount,
                    code.co_exceptiontable, arg_types, bindings,
                    sys.implementation.cache_tag, sysconfig.get_config_var("SOABI"),
                    sys.version_info[:3], platform.machine(), sys.platform,
                    "zig-0.14.1-ReleaseFast-baseline", self.config.enable_gil_release,
                    self.config.gil_release_min_work)
        # Marshal version 2 does not encode reference counts or object sharing.
        try:
            digest = hashlib.sha256(marshal.dumps(identity, 2)).hexdigest()
        except (TypeError, ValueError):
            return None
        return self._cache_dir / (digest + ".json")

    def read_manifest(self, path):
        if path is None:
            return None
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data.get("rejection"), str):
                return data
            name = data["artifact"]
            if not isinstance(name, str) or name != Path(name).name or not name.startswith("za_"):
                return None
            if not (self._cache_dir / name).is_file():
                return None
            return data
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def save_manifest(self, path, result, keys, uses_builtins, optimizations):
        if path is None or self._get_zig_version() != "0.14.1":
            return
        data = dict(artifact=result.so_path.name, keys=keys, builtins=uses_builtins,
                    optimizations=optimizations)
        self._write_manifest(path, data)

    def save_rejection(self, path, reason):
        if path is not None:
            self._write_manifest(path, {"rejection": reason})

    def _write_manifest(self, path, data):
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._cache_dir, delete=False, mode="w") as tmp:
            json.dump(data, tmp)
        os.replace(tmp.name, path)
        self._trim("*.json")

    def _enforce_cache_limit(self) -> None:
        if not self.config.enable_disk_cache:
            return
        self._trim("*.dylib" if sys.platform == "darwin" else "*.so")

    def _trim(self, pattern):
        files = []
        for p in self._cache_dir.glob(pattern):
            try:
                files.append((p.stat().st_mtime_ns, p))
            except FileNotFoundError:
                continue
        files.sort()
        excess = len(files) - self.config.max_cache_entries
        for _, p in files[: max(0, excess)]:
            try:
                p.unlink()
            except OSError:
                pass

    def compile_source(self, zig_source: str) -> CompileResult:
        zig = self._ensure_zig()
        if not zig:
            raise RuntimeError("Zig compiler not found (install ziglang==0.14.1 or set ZIG)")
        self._ensure_dirs()

        key = self._cache_key(zig_source)
        ext = ".dylib" if sys.platform == "darwin" else ".so"
        target_so = self._cache_dir / f"za_{key}{ext}"

        # A small fixed set of advisory locks also covers separate interpreters.
        with (self._cache_dir / (key[0] + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._compile_locked(zig_source, key, target_so, ext)

    def _compile_locked(self, zig_source, key, target_so, ext):
        if self.config.enable_disk_cache and target_so.exists():
            t0 = time.perf_counter()
            # Touch mtime for LRU tracking
            try:
                os.utime(target_so, None)
            except OSError:
                pass
            return CompileResult(
                so_path=target_so,
                cache_key=key,
                cache_hit=True,
                compile_ms=(time.perf_counter() - t0) * 1000.0,
                zig_source=zig_source,
            )

        t0 = time.perf_counter()
        if self._compiled_count >= self.config.max_compiled_per_process:
            raise RuntimeError("Reached max_compiled_per_process budget")
        with tempfile.TemporaryDirectory(prefix="zigaccel_build_") as tmp:
            tmp_path = Path(tmp)
            src_file = tmp_path / "kernel.zig"
            src_file.write_text(zig_source, encoding="utf-8")
            out_tmp = tmp_path / f"za_{key}{ext}"

            cmd = [
                self._zig,
                "build-lib",
                str(src_file),
                "-dynamic",
                "-O",
                "ReleaseFast",
                "-fPIC",
                "-mcpu=baseline",
                "-lc",
                f"-femit-bin={out_tmp}",
            ]
            if sys.platform == "darwin":
                cmd.extend(["-undefined", "dynamic_lookup"])

            env = dict(os.environ)
            env["ZIG_GLOBAL_CACHE_DIR"] = str(self._zig_global_cache)
            env["ZIG_LOCAL_CACHE_DIR"] = str(tmp_path / "local-cache")

            proc = subprocess.run(
                cmd,
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Zig compilation failed (rc={proc.returncode}):\n{proc.stderr}\n--- SOURCE ---\n{zig_source[:2000]}"
                )

            # Atomic move into cache directory
            staged = self._cache_dir / f".tmp_{os.getpid()}_{key}{ext}"
            shutil.copy2(out_tmp, staged)
            os.replace(staged, target_so)

        self._compiled_count += 1
        self._enforce_cache_limit()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return CompileResult(
            so_path=target_so,
            cache_key=key,
            cache_hit=False,
            compile_ms=elapsed_ms,
            zig_source=zig_source,
        )
