"""Runtime configuration for epona (zero-dataclasses, lazy pathlib for fast cold startup)."""

import os

_DEFAULT_EXCLUDED_MODULE_PREFIXES = (
    "epona",
    "importlib",
    "_frozen_importlib",
    "_frozen_importlib_external",
    "pkgutil",
    "inspect",
    "dis",
    "ast",
    "tokenize",
    "typing",
    "abc",
    "re",
    "enum",
    "functools",
    "weakref",
    "_weakrefset",
    "sysconfig",
    "copyreg",
    "copy",
    "contextlib",
    "pathlib",
    "posixpath",
    "genericpath",
    "ntpath",
    "warnings",
    "logging",
    "unittest",
    "pytest",
    "_pytest",
    "pluggy",
    "hypothesis",
    "pydantic._internal",
)


def _default_cache_dir_str():
    env = os.environ.get("EPONA_CACHE_DIR")
    if env:
        return env
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "epona")


def default_cache_dir():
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
        "enable_library_pipelines",
        "enable_networkx_link_prediction",
        "enable_generator_fusion",
        "lazy_initialization",
        "enable_record_loops",
        "enable_object_vm",
        "enable_normalized_convolution",
        "enable_partial_execution",
        "enable_semantic_ir",
        "enable_experimental_semantics",
        "enable_semantic_rewrites",
        "enable_incremental",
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
        enable_tier1=True,
        enable_tier2=True,
        enable_tier3=True,
        enable_pydantic_override=False,
        enable_decimal_json=False,
        hot_threshold=16,
        loop_threshold=2,
        cache_dir=None,
        max_cache_entries=256,
        max_compiled_per_process=128,
        max_compile_time_ms=15_000.0,
        enable_profitability_model=True,
        enable_disk_cache=True,
        enable_zig_jit=True,
        enable_ir_vm=True,
        enable_scalar_evolution=False,
        enable_prepared_sequences=False,
        enable_set_algebra=True,
        enable_guarded_objects=False,
        enable_library_pipelines=True,
        enable_networkx_link_prediction=False,
        enable_generator_fusion=True,
        lazy_initialization=True,
        enable_record_loops=False,
        enable_object_vm=False,
        enable_normalized_convolution=False,
        enable_partial_execution=False,
        enable_semantic_ir=True,
        enable_experimental_semantics=False,
        enable_semantic_rewrites=True,
        enable_incremental=False,
        enable_gil_release=True,
        gil_release_min_work=2048,
        measure_native_time=False,
        telemetry_level=1,
        admission_diagnostics=False,
        profile_only=False,
        strict_verify=False,
        verbose=False,
        excluded_module_prefixes=_DEFAULT_EXCLUDED_MODULE_PREFIXES,
    ):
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
        self.enable_library_pipelines = enable_library_pipelines
        self.enable_networkx_link_prediction = enable_networkx_link_prediction
        self.enable_generator_fusion = enable_generator_fusion
        self.lazy_initialization = lazy_initialization
        self.enable_record_loops = enable_record_loops
        self.enable_object_vm = enable_object_vm
        self.enable_normalized_convolution = enable_normalized_convolution
        self.enable_partial_execution = enable_partial_execution
        self.enable_semantic_ir = enable_semantic_ir
        self.enable_experimental_semantics = enable_experimental_semantics
        self.enable_semantic_rewrites = enable_semantic_rewrites
        self.enable_incremental = enable_incremental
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
    def cache_dir(self):
        from pathlib import Path

        if self._cache_dir is None:
            self._cache_dir = Path(_default_cache_dir_str())
        elif not isinstance(self._cache_dir, Path):
            self._cache_dir = Path(self._cache_dir)
        return self._cache_dir

    @cache_dir.setter
    def cache_dir(self, value):
        self._cache_dir = value

    def __repr__(self):
        return (
            f"AccelConfig(enable_tier1={self.enable_tier1!r}, enable_tier2={self.enable_tier2!r}, "
            f"enable_tier3={self.enable_tier3!r}, hot_threshold={self.hot_threshold!r}, "
            f"loop_threshold={self.loop_threshold!r})"
        )
