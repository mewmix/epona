"""Structured hit, miss, fallback, compilation, and coverage telemetry."""

from __future__ import annotations


class _IntCounter(dict):
    """Lightweight dict-backed integer counter avoiding eager `collections` import at startup."""

    __slots__ = ()

    def __missing__(self, key):
        return 0

    def copy(self):
        return _IntCounter(self)


class CompilationRecord:
    __slots__ = (
        "qualname",
        "filename",
        "lineno",
        "tier",
        "arg_types",
        "compile_ms",
        "cache_hit",
        "optimizations",
        "reason",
        "so_path",
    )

    def __init__(
        self,
        qualname: str,
        filename: str,
        lineno: int,
        tier: str,  # "tier3-kernel" | "tier3-zig" | "rejected"
        arg_types: tuple[str, ...],
        compile_ms: float = 0.0,
        cache_hit: bool = False,
        optimizations: tuple[str, ...] = (),
        reason: str = "",
        so_path: str = "",
    ) -> None:
        self.qualname = qualname
        self.filename = filename
        self.lineno = lineno
        self.tier = tier
        self.arg_types = arg_types
        self.compile_ms = compile_ms
        self.cache_hit = cache_hit
        self.optimizations = optimizations
        self.reason = reason
        self.so_path = so_path


class Telemetry:
    __slots__ = (
        "tier1_hits",
        "tier1_fallbacks",
        "tier1_stat_providers",
        "tier2_hits",
        "tier2_fallbacks",
        "tier2_schemas_compiled",
        "tier3_compilations",
        "tier3_cache_hits",
        "tier3_cache_misses",
        "tier3_kernel_matches",
        "tier3_rejected",
        "tier3_total_compile_ms",
        "profiled_functions",
    )

    def __init__(self) -> None:
        self.tier1_hits: _IntCounter = _IntCounter()
        self.tier1_fallbacks: _IntCounter = _IntCounter()
        self.tier1_stat_providers: list[tuple[str, Any]] = []
        self.tier2_hits: _IntCounter = _IntCounter()
        self.tier2_fallbacks: _IntCounter = _IntCounter()
        self.tier2_schemas_compiled: int = 0
        self.tier3_compilations: list[CompilationRecord] = []
        self.tier3_cache_hits: int = 0
        self.tier3_cache_misses: int = 0
        self.tier3_kernel_matches: int = 0
        self.tier3_rejected: int = 0
        self.tier3_total_compile_ms: float = 0.0
        self.profiled_functions: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        self.tier1_hits.clear()
        self.tier1_fallbacks.clear()
        self.tier1_stat_providers.clear()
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

    def snapshot(self, hook_stats: dict[str, Any] | None = None,
                 json_decimal: dict[str, Any] | None = None) -> dict[str, Any]:
        hs = hook_stats or {}
        by_t1_h = _IntCounter(self.tier1_hits)
        by_t1_f = _IntCounter(self.tier1_fallbacks)
        for name, prov in self.tier1_stat_providers:
            try:
                ph, pf = prov.stats()
            except Exception:
                continue
            if ph:
                by_t1_h[name] += ph
            if pf:
                by_t1_f[name] += pf
        t1_h = sum(by_t1_h.values())
        t1_f = sum(by_t1_f.values())
        by_t2_h = dict(self.tier2_hits)
        by_t2_f = dict(self.tier2_fallbacks)
        if json_decimal:
            for direction in ("encode", "decode"):
                provider = f"json_decimal_{direction}"
                if hits := json_decimal[f"{direction}_hits"]:
                    by_t2_h[provider] = hits
                if fallbacks := json_decimal[f"{direction}_fallbacks"]:
                    by_t2_f[provider] = fallbacks
        t2_h = sum(by_t2_h.values())
        t2_f = sum(by_t2_f.values())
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
                "by_kernel_hits": dict(by_t1_h),
                "by_kernel_fallbacks": dict(by_t1_f),
            },
            "tier2": {
                "hits": t2_h,
                "fallbacks": t2_f,
                "schemas_compiled": self.tier2_schemas_compiled,
                "by_schema_hits": by_t2_h,
                "by_schema_fallbacks": by_t2_f,
                **({"json_decimal": json_decimal} if json_decimal else {}),
            },
            "tier3": {
                "eval_calls": total_eval,
                "native_hits": t3_h,
                "guard_fails": t3_f,
                "invalidations": int(hs.get("invalidations", 0)),
                "compile_triggers": int(hs.get("compile_triggers", 0)),
                "kernel_matches": self.tier3_kernel_matches + int(hs.get("fast_kernel_matches", 0)),
                "fast_kernel_matches": int(hs.get("fast_kernel_matches", 0)),
                "vm_compiled": sum(1 for r in self.tier3_compilations if r.tier == "tier3-vm"),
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
                        **({"native_artifact": r.so_path} if r.so_path else {}),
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
