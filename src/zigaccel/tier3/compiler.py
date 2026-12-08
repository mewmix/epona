"""Content-addressed Zig JIT compiler & bounded disk cache for Tier 3."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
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
        self._cache_dir = config.cache_dir / "v1"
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

    def _enforce_cache_limit(self) -> None:
        if not self.config.enable_disk_cache:
            return
        files = sorted(
            self._cache_dir.glob("*.so"),
            key=lambda p: p.stat().st_mtime,
        )
        excess = len(files) - self.config.max_cache_entries
        for p in files[: max(0, excess)]:
            try:
                p.unlink()
            except OSError:
                pass

    def compile_source(self, zig_source: str) -> CompileResult:
        zig = self._ensure_zig()
        if not zig:
            raise RuntimeError("Zig compiler not found (install ziglang==0.14.1 or set ZIG)")
        if self._compiled_count >= self.config.max_compiled_per_process:
            raise RuntimeError("Reached max_compiled_per_process budget")
        self._ensure_dirs()

        key = self._cache_key(zig_source)
        ext = ".dylib" if sys.platform == "darwin" else ".so"
        target_so = self._cache_dir / f"za_{key}{ext}"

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
