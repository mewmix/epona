"""Runtime configuration for zigaccel."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def default_cache_dir() -> Path:
    env = os.environ.get("ZIGACCEL_CACHE_DIR")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "zigaccel"


@dataclass
class AccelConfig:
    """Controls all three execution tiers, caches, and guard/telemetry behavior."""

    enable_tier1: bool = True
    enable_tier2: bool = True
    enable_tier3: bool = True
    # Empirically, Rust pydantic_core outperforms abi3 single-item BaseModel construction on trivial
    # models without Python validators; keep opt-in while jsonschema/batch/fused schemas run by default.
    enable_pydantic_override: bool = False

    # Tier 3 hot-path trigger thresholds
    hot_threshold: int = 16
    loop_threshold: int = 2

    # Compile & cache budgets (bounded resource consumption)
    cache_dir: Path = field(default_factory=default_cache_dir)
    max_cache_entries: int = 256
    max_compiled_per_process: int = 128
    enable_disk_cache: bool = True
    enable_zig_jit: bool = True
    enable_gil_release: bool = True
    gil_release_min_work: int = 2048

    # Telemetry & diagnostics (0=off, 1=counters, 2=sampled_timing, 3=detailed_timing)
    measure_native_time: bool = False
    telemetry_level: int = 1
    profile_only: bool = False
    strict_verify: bool = False
    verbose: bool = False

    # Modules excluded from automatic Tier 3 compilation (never accelerate ourselves or stdlib internals)
    excluded_module_prefixes: tuple[str, ...] = (
        "zigaccel",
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
