"""Content-addressed Zig JIT compiler & bounded disk cache for Tier 3."""

from __future__ import annotations

import builtins
from contextlib import contextmanager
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
from pathlib import Path

from epona.config import AccelConfig
from epona.native_loader import BUILTIN_RANGE
from epona.tier3.bytecode_frontend import BYTECODE_FRONTEND_FINGERPRINT

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def _shared_lib_ext() -> str:
    if sys.platform == "darwin":
        return ".dylib"
    if sys.platform == "win32":
        return ".dll"
    return ".so"


@contextmanager
def _exclusive_file_lock(lock_path: Path):
    with lock_path.open("a+b") as lock:
        if sys.platform == "win32":
            lock.seek(0)
            # Ensure at least 1 byte exists for msvcrt.locking.
            if lock.tell() == 0 and lock_path.stat().st_size == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.01)
            try:
                yield
            finally:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


class CompileResult:
    __slots__ = ("so_path", "cache_key", "cache_hit", "compile_ms", "zig_source")

    def __init__(
        self,
        so_path: Path,
        cache_key: str,
        cache_hit: bool,
        compile_ms: float,
        zig_source: str,
    ) -> None:
        self.so_path = so_path
        self.cache_key = cache_key
        self.cache_hit = cache_hit
        self.compile_ms = compile_ms
        self.zig_source = zig_source


def find_zig_executable() -> str | None:
    zig = os.environ.get("ZIG") or shutil.which("zig")
    if zig:
        return zig
    spec = importlib.util.find_spec("ziglang")
    if spec and spec.origin:
        exe_name = "zig.exe" if sys.platform == "win32" else "zig"
        cand = Path(spec.origin).with_name(exe_name)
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
        env_zig_cache = os.environ.get("ZIG_GLOBAL_CACHE_DIR")
        self._zig_global_cache = Path(env_zig_cache) if env_zig_cache else (config.cache_dir / "zig-global-cache")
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

    @staticmethod
    def _abi_tag() -> str:
        return str(sysconfig.get_config_var("SOABI") or sysconfig.get_config_var("EXT_SUFFIX") or "")

    def _cache_key(self, zig_source: str) -> str:
        h = hashlib.sha256()
        h.update(zig_source.encode("utf-8"))
        soabi = self._abi_tag()
        h.update(
            f"|py={sys.version_info[:2]}|soabi={soabi}|bf={BYTECODE_FRONTEND_FINGERPRINT}"
            f"|zig={self._get_zig_version()}|arch={platform.machine()}|{sys.platform}".encode()
        )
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
                expected = BUILTIN_RANGE if name == "range" else getattr(builtins, name, None)
                if (value is None or value is not expected
                        or getattr(value, "__module__", None) != "builtins"
                        or getattr(value, "__name__", None) != name):
                    return None
                bindings.append((name, "builtin"))
        # Bump the format when changing the lifter, optimizer, codegen or native ABI.
        identity = ("manifest-5-kernel-selection-v2", BYTECODE_FRONTEND_FINGERPRINT,
                    code.co_code, code.co_consts, code.co_names,
                    code.co_varnames, code.co_flags, code.co_argcount, code.co_kwonlyargcount,
                    code.co_exceptiontable, arg_types, bindings,
                    sys.implementation.cache_tag, self._abi_tag(),
                    sys.version_info[:3], platform.machine(), sys.platform,
                    "zig-0.14.1-ReleaseFast-baseline", self.config.enable_gil_release,
                    self.config.gil_release_min_work)
        if self.config.enable_ir_vm and self.config.enable_scalar_evolution:
            identity += ("experimental-scalar-evolution-v2",)
        # Marshal version 2 does not encode reference counts or object sharing.
        try:
            digest = hashlib.sha256(marshal.dumps(identity, 2)).hexdigest()
        except (TypeError, ValueError):
            return None
        return self._cache_dir / (digest + ".json")

    def _manifest_meta(self) -> dict[str, object]:
        return {
            "schema_version": 5,
            "frontend": BYTECODE_FRONTEND_FINGERPRINT,
            "abi": f"{sys.implementation.cache_tag}:{self._abi_tag()}:{sys.version_info[:3]}",
            "target": f"{platform.machine()}:{sys.platform}:zig-0.14.1-ReleaseFast-baseline",
            "enable_gil_release": bool(self.config.enable_gil_release),
            "gil_release_min_work": int(self.config.gil_release_min_work),
        }

    def read_manifest(self, path):
        if path is None:
            return None
        try:
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict):
                return None
            meta = self._manifest_meta()
            for k, expected in meta.items():
                if data.get(k) != expected:
                    return None
            if "rejection" in data:
                if isinstance(data["rejection"], str):
                    return data
                return None
            name = data.get("artifact")
            ext = _shared_lib_ext()
            if (not isinstance(name, str) or name != Path(name).name
                    or not name.startswith("za_") or not name.endswith(ext)):
                return None
            keys = data.get("keys")
            if keys is not None and not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
                return None
            if not isinstance(data.get("builtins"), bool):
                return None
            opts = data.get("optimizations")
            if not (isinstance(opts, list) and all(isinstance(o, str) for o in opts)):
                return None
            art = self._cache_dir / name
            if not art.is_file() or art.is_symlink():
                return None
            return data
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def save_manifest(self, path, result, keys, uses_builtins, optimizations):
        if path is None or self._get_zig_version() != "0.14.1":
            return
        data = self._manifest_meta()
        data.update(
            artifact=result.so_path.name,
            keys=list(keys) if keys is not None else None,
            builtins=bool(uses_builtins),
            optimizations=list(optimizations),
        )
        self._write_manifest(path, data)

    def save_rejection(self, path, reason):
        if path is not None:
            data = self._manifest_meta()
            data["rejection"] = str(reason)
            self._write_manifest(path, data)

    def _write_manifest(self, path, data):
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(dir=self._cache_dir, delete=False, mode="w") as tmp:
                tmp_name = tmp.name
                json.dump(data, tmp)
            os.replace(tmp_name, path)
            tmp_name = None
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        self._trim("*.json")

    def _enforce_cache_limit(self) -> None:
        if not self.config.enable_disk_cache:
            return
        self._trim(f"*{_shared_lib_ext()}")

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
        ext = _shared_lib_ext()
        target_so = self._cache_dir / f"za_{key}{ext}"

        # A small fixed set of advisory locks also covers separate interpreters.
        with _exclusive_file_lock(self._cache_dir / (key[0] + ".lock")):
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
        with tempfile.TemporaryDirectory(prefix="epona_build_") as tmp:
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
                "-mcpu=baseline",
                f"-femit-bin={out_tmp}",
            ]
            if sys.platform == "win32":
                plat = sysconfig.get_platform().lower()
                win_arch = "aarch64" if "arm64" in plat else "x86_64"
                cmd.extend(["-target", f"{win_arch}-windows-gnu"])
            else:
                cmd.extend(["-lc", "-fPIC"])
                if sys.platform == "darwin":
                    # Zig's Mach-O linker resolves these references against
                    # the embedding CPython process when it loads the dylib.
                    cmd.append("-fallow-shlib-undefined")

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

            # Atomic move into cache directory (on Windows, skip overwrite if identical content-addressed DLL is loaded)
            staged = self._cache_dir / f".tmp_{os.getpid()}_{key}{ext}"
            shutil.copy2(out_tmp, staged)
            try:
                os.replace(staged, target_so)
            except PermissionError:
                if sys.platform == "win32" and target_so.exists():
                    try:
                        staged.unlink()
                    except OSError:
                        pass
                else:
                    raise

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
