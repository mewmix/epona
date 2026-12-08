"""zigaccel: Generalized transparent native acceleration runtime for CPython powered by Zig.

Programmatic API:
    import zigaccel
    zigaccel.install()    # Activate all three acceleration tiers transparently
    ...
    print(zigaccel.stats())
    zigaccel.uninstall()
"""

from __future__ import annotations

from typing import Any, Callable

from zigaccel.config import AccelConfig
from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, HOOK_AVAILABLE, core, hook
from zigaccel.telemetry import Telemetry
from zigaccel.tier1.builtin_kernels import register_builtin_kernels
from zigaccel.tier1.registry import ComposedKernel, KernelRegistry, KernelSpec
from zigaccel.tier2.binary_schema import BinaryField, BinaryLayout
from zigaccel.tier2.descriptors import CompiledSchema, compile_schema
from zigaccel.tier2.jsonschema_hook import JsonSchemaAccelerator, compile_json_schema
from zigaccel.tier2.pydantic_hook import PydanticAccelerator
from zigaccel.tier3.pipeline import Tier3Pipeline
from zigaccel.verifier import ParityMismatch, verify_callable_parity

__version__ = "0.1.0"


class AcceleratorRuntime:
    """Unified controller coordinating Tier 1, Tier 2, and Tier 3 acceleration."""

    def __init__(self, config: AccelConfig | None = None) -> None:
        self.config = config or AccelConfig()
        self.telemetry = Telemetry()
        self.tier1 = KernelRegistry(telemetry=self.telemetry)
        self.tier2_pydantic = PydanticAccelerator(telemetry=self.telemetry)
        self.tier2_jsonschema = JsonSchemaAccelerator(telemetry=self.telemetry)
        self.tier3 = Tier3Pipeline(config=self.config, telemetry=self.telemetry)
        self._installed = False
        register_builtin_kernels(self.tier1)

    @property
    def is_installed(self) -> bool:
        return self._installed

    def install(self) -> AcceleratorRuntime:
        if self._installed:
            return self
        if self.config.enable_tier2:
            if self.config.enable_pydantic_override:
                self.tier2_pydantic.install()
            self.tier2_jsonschema.install()
            self.tier1.register_module_hook("jsonschema", self.tier2_jsonschema._activate_module)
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
        self.tier3.uninstall()
        self.tier2_jsonschema.uninstall()
        self.tier2_pydantic.uninstall()
        self.tier1.uninstall()
        self._installed = False

    def stats(self) -> dict[str, Any]:
        self.tier2_pydantic.sync_telemetry()
        hs = hook.get_stats() if HOOK_AVAILABLE else {}
        return self.telemetry.snapshot(hook_stats=hs)

    def reset_stats(self) -> None:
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
