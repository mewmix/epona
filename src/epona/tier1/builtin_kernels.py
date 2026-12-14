"""Built-in strictly sound, bit-exact Tier 1 native kernel registrations and compositions."""

from __future__ import annotations

from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from epona.tier1.registry import KernelRegistry, KernelSpec


def _binascii_unhexlify_fast(hexstr: Any) -> Any:
    # binascii.unhexlify rejects 0x prefix, odd length, non-hex chars, and non-ASCII str.
    # On any non-canonical input, core.try_unhex returns GUARD_FALLBACK so stock binascii
    # raises the exact binascii.Error / TypeError / ValueError.
    return core.try_unhex(hexstr, False)


def _binascii_hexlify_fast(data: Any) -> Any:
    return core.try_hex_encode(data)


def _fused_unhex_byte_freq(hexstr: Any) -> Any:
    raw = core.try_unhex(hexstr, True)
    if raw is GUARD_FALLBACK:
        return GUARD_FALLBACK
    return core.try_byte_freq(raw)


def _fused_filter_affine_sum_f64(xs: Any, threshold: float, scale: float, bias: float) -> Any:
    return core.try_fused_filter_affine_sum(xs, 1, threshold, scale, bias)


def _fused_xor_byte_freq(data: Any, key: Any) -> Any:
    xored = core.try_xor_bytes(data, key)
    if xored is GUARD_FALLBACK:
        return GUARD_FALLBACK
    return core.try_byte_freq(xored)


def register_builtin_kernels(registry: KernelRegistry, *, library_pipelines=False) -> None:
    """Register portable native kernel compositions (avoiding Python-wrapper regressions on C stdlib calls).

    Empirically, wrapping CPython's C `binascii.unhexlify` with a Python dispatch shim regresses
    single-call latency (0.16x). Instead, SIMD hex/XOR/filter-reduce kernels are exposed via
    zero-overhead C entrypoints (`core.try_unhex`, `core.try_parallel_unhex_batch`) and fused
    native compositions, while Tier 1 auto-substitution targets pure-Python callables.
    """
    if not CORE_AVAILABLE:
        return

    # Native kernel compositions (single native crossing, zero intermediate boxing)
    registry.register_composition(
        ("binascii.unhexlify", "byte_freq"),
        _fused_unhex_byte_freq,
    )
    registry.register_composition(
        ("filter_gt", "affine_map", "sum"),
        _fused_filter_affine_sum_f64,
    )
    registry.register_composition(
        ("xor_bytes", "byte_freq"),
        _fused_xor_byte_freq,
    )

    from epona.tier1.eth_hooks import register_eth_hooks
    register_eth_hooks(registry)

    from epona.tier1.app_hooks import register_app_hooks
    register_app_hooks(registry, library_pipelines=library_pipelines)

