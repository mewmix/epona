"""Structured hit, miss, fallback, compilation, and coverage telemetry."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CompilationRecord:
    qualname: str
    filename: str
    lineno: int
    tier: str  # "tier3-kernel" | "tier3-zig" | "rejected"
    arg_types: tuple[str, ...]
    compile_ms: float = 0.0
    cache_hit: bool = False
    optimizations: tuple[str, ...] = ()
    reason: str = ""
    so_path: str = ""


@dataclass
class Telemetry:
    # Tier 1 kernel counters
    tier1_hits: Counter[str] = field(default_factory=Counter)
    tier1_fallbacks: Counter[str] = field(default_factory=Counter)

    # Tier 2 schema counters
    tier2_hits: Counter[str] = field(default_factory=Counter)
    tier2_fallbacks: Counter[str] = field(default_factory=Counter)
    tier2_schemas_compiled: int = 0

    # Tier 3 compilation & cache counters
    tier3_compilations: list[CompilationRecord] = field(default_factory=list)
    tier3_cache_hits: int = 0
    tier3_cache_misses: int = 0
    tier3_kernel_matches: int = 0
    tier3_rejected: int = 0
    tier3_total_compile_ms: float = 0.0

    # Profile observations (for `zigaccel profile` / `analyze`)
    profiled_functions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def reset(self) -> None:
        self.tier1_hits.clear()
        self.tier1_fallbacks.clear()
        self.tier2_hits.clear()
        self.tier2_fallbacks.clear()
        self.tier2_schemas_compiled = 0
        self.tier3_compilations.clear()
        self.tier3_cache_hits = 0
        self.tier3_cache_misses = 0
        self.tier3_kernel_matches = 0
        self.tier3_rejected = 0
        self.tier3_total_compile_ms = 0.0
        self.profiled_functions.clear()

    def snapshot(self, hook_stats: dict[str, Any] | None = None) -> dict[str, Any]:
        hs = hook_stats or {}
        t1_h = sum(self.tier1_hits.values())
        t1_f = sum(self.tier1_fallbacks.values())
        t2_h = sum(self.tier2_hits.values())
        t2_f = sum(self.tier2_fallbacks.values())
        t3_h = int(hs.get("native_hits", 0))
        t3_f = int(hs.get("guard_fails", 0))
        total_eval = int(hs.get("eval_calls", 0))

        total_hits = t1_h + t2_h + t3_h
        total_fb = t1_f + t2_f + t3_f
        native_coverage = (t3_h / total_eval) if total_eval > 0 else 0.0
        cache_total = self.tier3_cache_hits + self.tier3_cache_misses
        cache_hit_rate = (self.tier3_cache_hits / cache_total) if cache_total > 0 else 0.0

        return {
            "tier1": {
                "hits": t1_h,
                "fallbacks": t1_f,
                "by_kernel_hits": dict(self.tier1_hits),
                "by_kernel_fallbacks": dict(self.tier1_fallbacks),
            },
            "tier2": {
                "hits": t2_h,
                "fallbacks": t2_f,
                "schemas_compiled": self.tier2_schemas_compiled,
                "by_schema_hits": dict(self.tier2_hits),
                "by_schema_fallbacks": dict(self.tier2_fallbacks),
            },
            "tier3": {
                "eval_calls": total_eval,
                "native_hits": t3_h,
                "guard_fails": t3_f,
                "invalidations": int(hs.get("invalidations", 0)),
                "compile_triggers": int(hs.get("compile_triggers", 0)),
                "kernel_matches": self.tier3_kernel_matches,
                "zig_compiled": sum(1 for r in self.tier3_compilations if r.tier == "tier3-zig"),
                "rejected": self.tier3_rejected,
                "cache_hits": self.tier3_cache_hits,
                "cache_misses": self.tier3_cache_misses,
                "cache_hit_rate": round(cache_hit_rate, 4),
                "total_compile_ms": round(self.tier3_total_compile_ms, 2),
                "native_coverage": round(native_coverage, 4),
                "functions": [
                    {
                        "qualname": r.qualname,
                        "tier": r.tier,
                        "arg_types": list(r.arg_types),
                        "compile_ms": round(r.compile_ms, 2),
                        "cache_hit": r.cache_hit,
                        "optimizations": list(r.optimizations),
                        "reason": r.reason,
                    }
                    for r in self.tier3_compilations
                ],
            },
            "summary": {
                "total_native_hits": total_hits,
                "total_fallbacks": total_fb,
                "hit_rate": round(total_hits / (total_hits + total_fb), 4)
                if (total_hits + total_fb) > 0
                else 0.0,
            },
        }
