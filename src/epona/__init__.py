"""epona: Generalized transparent native acceleration runtime for CPython powered by Zig.

Programmatic API:
    import epona
    epona.install()    # Activate all three acceleration tiers transparently
    ...
    print(epona.stats())
    epona.uninstall()
"""

from __future__ import annotations

import sys
from functools import cached_property
from importlib import import_module

_EXPORTS = {
    "AccelConfig": "config",
    "Telemetry": "telemetry",
    "core": "native_loader", "hook": "native_loader",
    "CORE_AVAILABLE": "native_loader", "HOOK_AVAILABLE": "native_loader",
    "GUARD_FALLBACK": "native_loader",
    "KernelSpec": "tier1.registry", "KernelRegistry": "tier1.registry",
    "ComposedKernel": "tier1.registry",
    "BinaryField": "tier2.binary_schema", "BinaryLayout": "tier2.binary_schema",
    "CompiledSchema": "tier2.descriptors", "compile_schema": "tier2.descriptors",
    "compile_json_schema": "tier2.jsonschema_hook",
    "JsonSchemaAccelerator": "tier2.jsonschema_hook",
    "PydanticAccelerator": "tier2.pydantic_hook",
    "Tier3Pipeline": "tier3.pipeline",
    "register_builtin_kernels": "tier1.builtin_kernels",
    "ParityMismatch": "verifier", "verify_callable_parity": "verifier",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(name)
    value = getattr(import_module("." + module, __name__), name)
    globals()[name] = value
    return value


__version__ = "0.1.0"


class _LazyModuleHookFinder:
    """Zero-dependency sys.meta_path hook for Tier 2 lazy module activation (keeps Tier 1 completely isolated)."""

    def __init__(self, target_name: str, callback) -> None:
        self._target = target_name
        self._callback = callback
        self._active = False

    def find_spec(self, fullname: str, path, target=None):
        if fullname != self._target or self._active:
            return None
        self._active = True
        try:
            for finder in sys.meta_path:
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(fullname, path, target)
                if spec is not None and spec.loader is not None:
                    orig_loader = spec.loader
                    cb = self._callback

                    class _WrapLoader:
                        def create_module(self, s):
                            return orig_loader.create_module(s) if hasattr(orig_loader, "create_module") else None

                        def exec_module(self, module):
                            orig_loader.exec_module(module)
                            cb(module)

                    spec.loader = _WrapLoader()
                    return spec
        finally:
            self._active = False
        return None


class AcceleratorRuntime:
    """Unified controller coordinating Tier 1, Tier 2, and Tier 3 acceleration."""

    def __init__(self, config: AccelConfig | None = None) -> None:
        from epona.config import AccelConfig

        self.config = config or AccelConfig()
        self._installed = False
        self._tier2_finder: _LazyModuleHookFinder | None = None

    @cached_property
    def telemetry(self):
        from epona.telemetry import Telemetry
        return Telemetry()

    @cached_property
    def tier1(self):
        from epona.tier1.registry import KernelRegistry
        from epona.tier1.builtin_kernels import register_builtin_kernels
        registry = KernelRegistry(telemetry=self.telemetry)
        register_builtin_kernels(registry)
        import os
        if os.environ.get("EPONA_SIMD_JSON") in ("decode", "1") and not self.config.enable_decimal_json:
            from epona.native_loader import hook
            if hasattr(hook, "_json_scanner"):
                from epona.tier1.json_backend import JsonBackend
                self._json_backend = JsonBackend(registry, self.telemetry)
        return registry

    @cached_property
    def tier2_pydantic(self):
        from epona.tier2.pydantic_hook import PydanticAccelerator
        return PydanticAccelerator(telemetry=self.telemetry)

    @cached_property
    def tier2_jsonschema(self):
        from epona.tier2.jsonschema_hook import JsonSchemaAccelerator
        return JsonSchemaAccelerator(telemetry=self.telemetry)

    def _activate_jsonschema(self, module):
        self.tier2_jsonschema.install()
        return self.tier2_jsonschema._activate_module(module)

    @cached_property
    def tier3(self):
        from epona.tier3.pipeline import Tier3Pipeline
        return Tier3Pipeline(config=self.config, telemetry=self.telemetry)

    @property
    def is_installed(self) -> bool:
        return self._installed

    def install(self) -> AcceleratorRuntime:
        if self._installed:
            return self
        if self.config.enable_tier2:
            if self.config.enable_pydantic_override:
                self.tier2_pydantic.install()
            if "jsonschema" in sys.modules:
                self._activate_jsonschema(sys.modules["jsonschema"])
            elif self.config.enable_tier1:
                self.tier1.register_module_hook("jsonschema", self._activate_jsonschema)
            else:
                finder = _LazyModuleHookFinder("jsonschema", self._activate_jsonschema)
                self._tier2_finder = finder
                sys.meta_path.insert(0, finder)
        if self.config.enable_tier2 and self.config.enable_decimal_json:
            from epona.tier2.decimal_json import DecimalJson

            self._decimal_json = DecimalJson(detailed=self.config.telemetry_level >= 2)
            self._decimal_json.install()
        if self.config.enable_tier3:
            self.tier3.install()
        if self.config.enable_tier1:
            self.tier1.install()
        from epona.native_loader import HOOK_AVAILABLE, hook
        self._fast_kernel_base = int(hook.get_stats().get("fast_kernel_matches", 0)) if HOOK_AVAILABLE else 0
        self._installed = True
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        if self._tier2_finder is not None:
            try:
                sys.meta_path.remove(self._tier2_finder)
            except ValueError:
                pass
            self._tier2_finder = None
        for name in ("tier3", "_decimal_json", "tier2_jsonschema", "tier2_pydantic", "tier1"):
            adapter = self.__dict__.get(name)
            if adapter is not None:
                adapter.uninstall()
        self._installed = False

    def stats(self) -> dict[str, Any]:
        from epona.native_loader import HOOK_AVAILABLE, hook
        if "tier2_pydantic" in self.__dict__:
            self.tier2_pydantic.sync_telemetry()
        if "_json_backend" in self.__dict__:
            self._json_backend.sync()
        hs = dict(hook.get_stats()) if HOOK_AVAILABLE else {}
        if self.config.enable_tier3:
            base = getattr(self, "_fast_kernel_base", 0)
            hs["fast_kernel_matches"] = max(0, int(hs.get("fast_kernel_matches", 0)) - base)
        else:
            hs["fast_kernel_matches"] = 0
        decimal_json = self.__dict__.get("_decimal_json")
        return self.telemetry.snapshot(hook_stats=hs, json_decimal=decimal_json.stats() if decimal_json else None)

    def reset_stats(self) -> None:
        from epona.native_loader import HOOK_AVAILABLE, hook
        self.telemetry.reset()
        if "_json_backend" in self.__dict__:
            self._json_backend.reset_stats()
        decimal_json = self.__dict__.get("_decimal_json")
        if decimal_json is not None:
            decimal_json.reset_stats()
        if HOOK_AVAILABLE:
            hook.reset_stats()
        self._fast_kernel_base = 0

    def analyze(self, fn: Callable[..., Any], *sample_args: Any) -> dict[str, Any]:
        return self.tier3.analyze_callable(fn, sample_args)

    def __enter__(self) -> AcceleratorRuntime:
        return self.install()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.uninstall()


_GLOBAL_RUNTIME: AcceleratorRuntime | None = None


def install(config: AccelConfig | None = None, **kwargs: Any) -> AcceleratorRuntime:
    """Install epona transparently into the active CPython interpreter."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None and _GLOBAL_RUNTIME.is_installed:
        return _GLOBAL_RUNTIME
    from epona.config import AccelConfig
    cfg = config or AccelConfig(**kwargs)
    _GLOBAL_RUNTIME = AcceleratorRuntime(cfg)
    return _GLOBAL_RUNTIME.install()


def uninstall() -> None:
    """Uninstall epona and restore stock CPython execution."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None:
        _GLOBAL_RUNTIME.uninstall()


def stats() -> dict[str, Any]:
    """Return structured telemetry across all three acceleration tiers."""
    if _GLOBAL_RUNTIME is None:
        from epona.telemetry import Telemetry
        return Telemetry().snapshot()
    return _GLOBAL_RUNTIME.stats()


def analyze(fn: Callable[..., Any], *sample_args: Any) -> dict[str, Any]:
    """Analyze whether a Python function is eligible for Tier 3 specialization."""
    rt = _GLOBAL_RUNTIME or AcceleratorRuntime()
    return rt.analyze(fn, *sample_args)


def get_runtime() -> AcceleratorRuntime | None:
    return _GLOBAL_RUNTIME


__all__ = [
    "__version__",
    "AccelConfig",
    "AcceleratorRuntime",
    "BinaryField",
    "BinaryLayout",
    "CompiledSchema",
    "ComposedKernel",
    "CORE_AVAILABLE",
    "GUARD_FALLBACK",
    "HOOK_AVAILABLE",
    "KernelRegistry",
    "KernelSpec",
    "ParityMismatch",
    "analyze",
    "compile_schema",
    "core",
    "get_runtime",
    "hook",
    "install",
    "stats",
    "uninstall",
    "verify_callable_parity",
]
