"""Runtime configuration for epona (zero-dataclasses, lazy pathlib for fast cold startup)."""

from __future__ import annotations

import os

_DEFAULT_EXCLUDED_MODULE_PREFIXES: tuple[str, ...] = (
    "epona",
    "importlib",
    "_frozen_importlib",
    "pkgutil",
    "inspect",
    "dis",
    "ast",
    "tokenize",
    "typing",
    "abc",
    "re",
    "warnings",
    "logging",
    "unittest",
    "pytest",
    "_pytest",
    "pluggy",
    "hypothesis",
    "pydantic._internal",
)


def _default_cache_dir_str() -> str:
    env = os.environ.get("EPONA_CACHE_DIR")
    if env:
        return env
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "epona")


def default_cache_dir() -> Path:
    from pathlib import Path

    return Path(_default_cache_dir_str())


class AccelConfig:
    """Controls all three execution tiers, caches, profitability gating, and guard/telemetry behavior."""

    __slots__ = (
        "enable_tier1",
        "enable_tier2",
        "enable_tier3",
        "enable_pydantic_override",
        "enable_decimal_json",
        "hot_threshold",
        "loop_threshold",
        "_cache_dir",
        "max_cache_entries",
        "max_compiled_per_process",
        "max_compile_time_ms",
        "enable_profitability_model",
        "enable_disk_cache",
        "enable_zig_jit",
        "enable_ir_vm",
        "enable_scalar_evolution",
        "enable_prepared_sequences",
        "enable_set_algebra",
        "enable_guarded_objects",
        "enable_record_loops",
        "enable_object_vm",
        "enable_normalized_convolution",
        "enable_partial_execution",
        "enable_gil_release",
        "gil_release_min_work",
        "measure_native_time",
        "telemetry_level",
        "admission_diagnostics",
        "profile_only",
        "strict_verify",
        "verbose",
        "excluded_module_prefixes",
    )

    def __init__(
        self,
        *,
        enable_tier1: bool = True,
        enable_tier2: bool = True,
        enable_tier3: bool = True,
        enable_pydantic_override: bool = False,
        enable_decimal_json: bool = False,
        hot_threshold: int = 16,
        loop_threshold: int = 2,
        cache_dir: Any = None,
        max_cache_entries: int = 256,
        max_compiled_per_process: int = 128,
        max_compile_time_ms: float = 15_000.0,
        enable_profitability_model: bool = True,
        enable_disk_cache: bool = True,
        enable_zig_jit: bool = True,
        enable_ir_vm: bool = True,
        enable_scalar_evolution: bool = False,
        enable_prepared_sequences: bool = False,
        enable_set_algebra: bool = True,
        enable_guarded_objects: bool = False,
        enable_record_loops: bool = False,
        enable_object_vm: bool = False,
        enable_normalized_convolution: bool = False,
        enable_partial_execution: bool = False,
        enable_gil_release: bool = True,
        gil_release_min_work: int = 2048,
        measure_native_time: bool = False,
        telemetry_level: int = 1,
        admission_diagnostics: bool = False,
        profile_only: bool = False,
        strict_verify: bool = False,
        verbose: bool = False,
        excluded_module_prefixes: tuple[str, ...] = _DEFAULT_EXCLUDED_MODULE_PREFIXES,
    ) -> None:
        self.enable_tier1 = enable_tier1
        self.enable_tier2 = enable_tier2
        self.enable_tier3 = enable_tier3
        # Empirically, Rust pydantic_core outperforms abi3 single-item BaseModel construction on trivial
        # models without Python validators; keep opt-in while jsonschema/batch/fused schemas run by default.
        self.enable_pydantic_override = enable_pydantic_override
        self.enable_decimal_json = enable_decimal_json
        self.hot_threshold = hot_threshold
        self.loop_threshold = loop_threshold
        self._cache_dir = cache_dir
        self.max_cache_entries = max_cache_entries
        self.max_compiled_per_process = max_compiled_per_process
        self.max_compile_time_ms = max_compile_time_ms
        self.enable_profitability_model = enable_profitability_model
        self.enable_disk_cache = enable_disk_cache
        self.enable_zig_jit = enable_zig_jit
        self.enable_ir_vm = enable_ir_vm
        self.enable_scalar_evolution = enable_scalar_evolution
        self.enable_prepared_sequences = enable_prepared_sequences
        self.enable_set_algebra = enable_set_algebra
        self.enable_guarded_objects = enable_guarded_objects
        self.enable_record_loops = enable_record_loops
        self.enable_object_vm = enable_object_vm
        self.enable_normalized_convolution = enable_normalized_convolution
        self.enable_partial_execution = enable_partial_execution
        self.enable_gil_release = enable_gil_release
        self.gil_release_min_work = gil_release_min_work
        self.measure_native_time = measure_native_time
        self.telemetry_level = telemetry_level
        self.admission_diagnostics = admission_diagnostics
        self.profile_only = profile_only
        self.strict_verify = strict_verify
        self.verbose = verbose
        self.excluded_module_prefixes = excluded_module_prefixes

    @property
    def cache_dir(self) -> Path:
        from pathlib import Path

        if self._cache_dir is None:
            self._cache_dir = Path(_default_cache_dir_str())
        elif not isinstance(self._cache_dir, Path):
            self._cache_dir = Path(self._cache_dir)
        return self._cache_dir

    @cache_dir.setter
    def cache_dir(self, value: Any) -> None:
        self._cache_dir = value

    def __repr__(self) -> str:
        return (
            f"AccelConfig(enable_tier1={self.enable_tier1!r}, enable_tier2={self.enable_tier2!r}, "
            f"enable_tier3={self.enable_tier3!r}, hot_threshold={self.hot_threshold!r}, "
            f"loop_threshold={self.loop_threshold!r})"
        )
