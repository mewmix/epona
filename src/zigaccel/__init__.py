"""zigaccel: Generalized transparent native acceleration runtime for CPython powered by Zig.

Programmatic API:
    import zigaccel
    zigaccel.install()    # Activate all three acceleration tiers transparently
    ...
    print(zigaccel.stats())
    zigaccel.uninstall()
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


class AcceleratorRuntime:
    """Unified controller coordinating Tier 1, Tier 2, and Tier 3 acceleration."""

    def __init__(self, config: AccelConfig | None = None) -> None:
        from zigaccel.config import AccelConfig

        self.config = config or AccelConfig()
        self._installed = False

    @cached_property
    def telemetry(self):
        from zigaccel.telemetry import Telemetry
        return Telemetry()

    @cached_property
    def tier1(self):
        from zigaccel.tier1.registry import KernelRegistry
        from zigaccel.tier1.builtin_kernels import register_builtin_kernels
        registry = KernelRegistry(telemetry=self.telemetry)
        register_builtin_kernels(registry)
        return registry

    @cached_property
    def tier2_pydantic(self):
        from zigaccel.tier2.pydantic_hook import PydanticAccelerator
        return PydanticAccelerator(telemetry=self.telemetry)

    @cached_property
    def tier2_jsonschema(self):
        from zigaccel.tier2.jsonschema_hook import JsonSchemaAccelerator
        return JsonSchemaAccelerator(telemetry=self.telemetry)

    def _activate_jsonschema(self, module):
        self.tier2_jsonschema.install()
        return self.tier2_jsonschema._activate_module(module)

    @cached_property
    def tier3(self):
        from zigaccel.tier3.pipeline import Tier3Pipeline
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
            self.tier1.register_module_hook("jsonschema", self._activate_jsonschema)
            if "jsonschema" in sys.modules:
                self._activate_jsonschema(sys.modules["jsonschema"])
        if self.config.enable_tier1:
            self.tier1.install()
        elif self.config.enable_tier2:
            # Ensure meta_path hook is active for lazy jsonschema imports even if tier1 kernels are off
            self.tier1.install()
        if self.config.enable_tier3:
            self.tier3.install()
        self._installed = True
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        for name in ("tier3", "tier2_jsonschema", "tier2_pydantic", "tier1"):
            adapter = self.__dict__.get(name)
            if adapter is not None:
                adapter.uninstall()
        self._installed = False

    def stats(self) -> dict[str, Any]:
        from zigaccel.native_loader import HOOK_AVAILABLE, hook
        if "tier2_pydantic" in self.__dict__:
            self.tier2_pydantic.sync_telemetry()
        hs = hook.get_stats() if HOOK_AVAILABLE else {}
        return self.telemetry.snapshot(hook_stats=hs)

    def reset_stats(self) -> None:
        from zigaccel.native_loader import HOOK_AVAILABLE, hook
        self.telemetry.reset()
        if HOOK_AVAILABLE:
            hook.reset_stats()

    def analyze(self, fn: Callable[..., Any], *sample_args: Any) -> dict[str, Any]:
        return self.tier3.analyze_callable(fn, sample_args)

    def __enter__(self) -> AcceleratorRuntime:
        return self.install()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.uninstall()


_GLOBAL_RUNTIME: AcceleratorRuntime | None = None


def install(config: AccelConfig | None = None, **kwargs: Any) -> AcceleratorRuntime:
    """Install zigaccel transparently into the active CPython interpreter."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None and _GLOBAL_RUNTIME.is_installed:
        return _GLOBAL_RUNTIME
    from zigaccel.config import AccelConfig
    cfg = config or AccelConfig(**kwargs)
    _GLOBAL_RUNTIME = AcceleratorRuntime(cfg)
    return _GLOBAL_RUNTIME.install()


def uninstall() -> None:
    """Uninstall zigaccel and restore stock CPython execution."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None:
        _GLOBAL_RUNTIME.uninstall()


def stats() -> dict[str, Any]:
    """Return structured telemetry across all three acceleration tiers."""
    if _GLOBAL_RUNTIME is None:
        from zigaccel.telemetry import Telemetry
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
