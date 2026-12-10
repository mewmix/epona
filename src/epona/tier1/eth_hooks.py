"""Transparent, compiler-free Tier 1 hooks for Ethereum ecosystem libraries.

Ports and generalizes the guarded Zig Keccak-256, EIP-55 address checksum,
RLP, and static+dynamic EVM ABI codecs inspired by `ape-zig-research`.
Zero Ethereum packages are imported unless the user's application imports them.
"""

from __future__ import annotations

import functools
import sys
import weakref
from typing import Any

from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from epona.tier1.registry import KernelRegistry


def register_eth_hooks(registry: KernelRegistry) -> None:
    """Register zero-import lazy module hooks for eth_utils, rlp, eth_abi/web3, and eth-ape."""
    if not CORE_AVAILABLE or not hasattr(core, "try_abi_encode"):
        return

    saved: list[tuple[Any, str, Any]] = []
    hits = registry._telemetry.tier1_hits
    fallbacks = registry._telemetry.tier1_fallbacks
    sentinel = GUARD_FALLBACK

    def _patch(owner: Any, attr: str, replacement: Any) -> Any:
        orig = getattr(owner, attr)
        if getattr(orig, "__epona_eth_patched__", False):
            return getattr(orig, "__epona_original__", orig)
        try:
            setattr(replacement, "__epona_eth_patched__", True)
            setattr(replacement, "__epona_original__", orig)
        except AttributeError:
            pass
        saved.append((owner, attr, orig))
        setattr(owner, attr, replacement)
        return orig

    # ------------------------------------------------------------------
    # 1. eth_utils.address (to_checksum_address & is_checksum_address)
    # ------------------------------------------------------------------
    try_to_ck = core.try_to_checksum_address
    try_is_ck = core.try_is_checksum_address
    ck_wrappers: dict[str, Any] = {}

    def _hook_eth_utils_address(mod: Any) -> None:
        orig_to = getattr(mod, "to_checksum_address", None)
        if orig_to is not None and not getattr(orig_to, "__epona_eth_patched__", False):
            @functools.wraps(orig_to)
            def _to_checksum_fast(value: Any) -> Any:
                res = try_to_ck(value)
                if res is not sentinel:
                    hits["eth_utils.to_checksum_address"] += 1
                    return res
                fallbacks["eth_utils.to_checksum_address"] += 1
                return orig_to(value)

            _patch(mod, "to_checksum_address", _to_checksum_fast)
            ck_wrappers["to_checksum_address"] = _to_checksum_fast

        orig_is = getattr(mod, "is_checksum_address", None)
        if orig_is is not None and not getattr(orig_is, "__epona_eth_patched__", False):
            @functools.wraps(orig_is)
            def _is_checksum_fast(value: Any) -> Any:
                res = try_is_ck(value)
                if res is not sentinel:
                    hits["eth_utils.is_checksum_address"] += 1
                    return res
                fallbacks["eth_utils.is_checksum_address"] += 1
                return orig_is(value)

            _patch(mod, "is_checksum_address", _is_checksum_fast)
            ck_wrappers["is_checksum_address"] = _is_checksum_fast

        eu = sys.modules.get("eth_utils")
        if eu is not None:
            _hook_eth_utils_root(eu)

    # ------------------------------------------------------------------
    # 2. eth_utils.crypto (keccak)
    # ------------------------------------------------------------------
    try_k_bytes = core.try_keccak256_bytes
    try_k_hex = core.try_keccak256_hexstr
    try_k_text = core.try_keccak256_text

    def _hook_eth_utils_crypto(mod: Any) -> None:
        orig_k = getattr(mod, "keccak", None)
        if orig_k is not None and not getattr(orig_k, "__epona_eth_patched__", False):
            @functools.wraps(orig_k)
            def _keccak_fast(primitive: Any = None, hexstr: Any = None, text: Any = None) -> Any:
                if hexstr is None and text is None:
                    if primitive is not None:
                        res = try_k_bytes(primitive)
                        if res is not sentinel:
                            hits["eth_utils.keccak"] += 1
                            return res
                elif primitive is None and text is None:
                    res = try_k_hex(hexstr)
                    if res is not sentinel:
                        hits["eth_utils.keccak"] += 1
                        return res
                elif primitive is None and hexstr is None:
                    res = try_k_text(text)
                    if res is not sentinel:
                        hits["eth_utils.keccak"] += 1
                        return res
                fallbacks["eth_utils.keccak"] += 1
                return orig_k(primitive, hexstr, text)

            _patch(mod, "keccak", _keccak_fast)
            ck_wrappers["keccak"] = _keccak_fast

        eu = sys.modules.get("eth_utils")
        if eu is not None:
            _hook_eth_utils_root(eu)

    def _hook_eth_utils_root(mod: Any) -> None:
        for attr_name in ("to_checksum_address", "is_checksum_address", "keccak"):
            w = ck_wrappers.get(attr_name)
            if w is not None and hasattr(mod, attr_name):
                cur = getattr(mod, attr_name)
                if cur is not w and not getattr(cur, "__epona_eth_patched__", False):
                    _patch(mod, attr_name, w)

    # ------------------------------------------------------------------
    # 3. rlp.codec (encode & decode)
    # ------------------------------------------------------------------
    try_rlp_enc = core.try_rlp_encode
    try_rlp_dec = core.try_rlp_decode
    rlp_wrappers: dict[str, Any] = {}

    def _hook_rlp_codec(mod: Any) -> None:
        orig_enc = getattr(mod, "encode", None)
        if orig_enc is not None and not getattr(orig_enc, "__epona_eth_patched__", False):
            @functools.wraps(orig_enc)
            def _rlp_encode_fast(obj: Any, sedes: Any = None, infer_serializer: bool = True, cache: bool = True) -> Any:
                if sedes is None and infer_serializer:
                    res = try_rlp_enc(obj)
                    if res is not sentinel:
                        hits["rlp.encode"] += 1
                        return res
                fallbacks["rlp.encode"] += 1
                return orig_enc(obj, sedes=sedes, infer_serializer=infer_serializer, cache=cache)

            _patch(mod, "encode", _rlp_encode_fast)
            rlp_wrappers["encode"] = _rlp_encode_fast

        orig_dec = getattr(mod, "decode", None)
        if orig_dec is not None and not getattr(orig_dec, "__epona_eth_patched__", False):
            @functools.wraps(orig_dec)
            def _rlp_decode_fast(
                rlp_bytes: Any,
                sedes: Any = None,
                strict: bool = True,
                recursive_cache: bool = False,
                **kwargs: Any,
            ) -> Any:
                if sedes is None and not kwargs and type(strict) is bool:
                    res = try_rlp_dec(rlp_bytes, strict)
                    if res is not sentinel:
                        hits["rlp.decode"] += 1
                        return res
                fallbacks["rlp.decode"] += 1
                return orig_dec(rlp_bytes, sedes=sedes, strict=strict, recursive_cache=recursive_cache, **kwargs)

            _patch(mod, "decode", _rlp_decode_fast)
            rlp_wrappers["decode"] = _rlp_decode_fast

        rmod = sys.modules.get("rlp")
        if rmod is not None:
            _hook_rlp_root(rmod)

    def _hook_rlp_root(mod: Any) -> None:
        for attr_name in ("encode", "decode"):
            w = rlp_wrappers.get(attr_name)
            if w is not None and hasattr(mod, attr_name):
                cur = getattr(mod, attr_name)
                if cur is not w and not getattr(cur, "__epona_eth_patched__", False):
                    _patch(mod, attr_name, w)

    # ------------------------------------------------------------------
    # 4. eth_abi.codec (ABIEncoder.encode & ABIDecoder.decode -> eth_abi + Web3.py)
    # ------------------------------------------------------------------
    try_abi_enc = core.try_abi_encode
    try_abi_dec = core.try_abi_decode
    verified_regs: dict[int, bool] = {}
    std_reg_state: dict[str, Any] = {"default_reg": None, "web3_enc_keys": None, "web3_dec_keys": None}

    def _is_standard_registry(reg: Any) -> bool:
        rid = id(reg)
        cached = verified_regs.get(rid)
        if cached is not None:
            return cached
        reg_mod = sys.modules.get("eth_abi.registry")
        if reg_mod is None:
            return False
        default_reg = getattr(reg_mod, "registry", None)
        if reg is default_reg:
            verified_regs[rid] = True
            return True
        if type(reg) is not getattr(reg_mod, "ABIRegistry", None):
            verified_regs[rid] = False
            return False
        # Verify whether this is Web3's strict registry (or an unmodified copy of default_registry)
        enc_map = getattr(getattr(reg, "_encoders", None), "_values", None)
        dec_map = getattr(getattr(reg, "_decoders", None), "_values", None)
        if not isinstance(enc_map, dict) or not isinstance(dec_map, dict):
            verified_regs[rid] = False
            return False
        if default_reg is not None:
            def_enc = getattr(getattr(default_reg, "_encoders", None), "_values", None)
            def_dec = getattr(getattr(default_reg, "_decoders", None), "_values", None)
            if enc_map == def_enc and dec_map == def_dec:
                verified_regs[rid] = True
                return True
        w3_abi = sys.modules.get("web3._utils.abi")
        if w3_abi is not None:
            if std_reg_state["web3_enc_keys"] is None:
                build_fn = getattr(w3_abi, "build_strict_registry", None)
                if build_fn is not None:
                    ref = build_fn()
                    std_reg_state["web3_enc_keys"] = dict(ref._encoders._values)
                    std_reg_state["web3_dec_keys"] = dict(ref._decoders._values)
            if (
                std_reg_state["web3_enc_keys"] is not None
                and enc_map == std_reg_state["web3_enc_keys"]
                and dec_map == std_reg_state["web3_dec_keys"]
            ):
                verified_regs[rid] = True
                return True
        verified_regs[rid] = False
        return False

    def _hook_eth_abi_registry(mod: Any) -> None:
        abi_reg_cls = getattr(mod, "ABIRegistry", None)
        if abi_reg_cls is None:
            return
        for method_name in ("register", "unregister", "register_encoder", "register_decoder"):
            orig_m = getattr(abi_reg_cls, method_name, None)
            if orig_m is not None and not getattr(orig_m, "__epona_eth_patched__", False):
                def _make_inv(fn: Any) -> Any:
                    @functools.wraps(fn)
                    def _wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
                        verified_regs.pop(id(self), None)
                        return fn(self, *args, **kwargs)
                    return _wrapped
                _patch(abi_reg_cls, method_name, _make_inv(orig_m))

    def _hook_eth_abi_codec(mod: Any) -> None:
        abi_codec_cls = getattr(mod, "ABICodec", None)
        abi_enc_cls = getattr(mod, "ABIEncoder", None)
        abi_dec_cls = getattr(mod, "ABIDecoder", None)
        if abi_codec_cls is None or abi_enc_cls is None or abi_dec_cls is None:
            return

        orig_enc = getattr(abi_enc_cls, "encode", None)
        if orig_enc is not None and not getattr(orig_enc, "__epona_eth_patched__", False):
            @functools.wraps(orig_enc)
            def _abi_encode_fast(self: Any, types: Any, args: Any) -> Any:
                if type(self) is abi_codec_cls and _is_standard_registry(self._registry):
                    res = try_abi_enc(types, args)
                    if res is not sentinel:
                        hits["eth_abi.encode"] += 1
                        return res
                fallbacks["eth_abi.encode"] += 1
                return orig_enc(self, types, args)

            _patch(abi_enc_cls, "encode", _abi_encode_fast)

        orig_dec = getattr(abi_dec_cls, "decode", None)
        if orig_dec is not None and not getattr(orig_dec, "__epona_eth_patched__", False):
            @functools.wraps(orig_dec)
            def _abi_decode_fast(self: Any, types: Any, data: Any, strict: bool = True) -> Any:
                if (
                    type(self) is abi_codec_cls
                    and type(strict) is bool
                    and _is_standard_registry(self._registry)
                ):
                    res = try_abi_dec(types, data, strict, False, None, None, None)
                    if res is not sentinel:
                        hits["eth_abi.decode"] += 1
                        return res
                fallbacks["eth_abi.decode"] += 1
                return orig_dec(self, types, data, strict=strict)

            _patch(abi_dec_cls, "decode", _abi_decode_fast)

        # If eth_abi.abi was already imported before epona.install(), rebind default_codec methods
        abi_mod = sys.modules.get("eth_abi.abi")
        if abi_mod is not None:
            _hook_eth_abi_abi(abi_mod)

    def _hook_eth_abi_abi(mod: Any) -> None:
        dc = getattr(mod, "default_codec", None)
        if dc is None:
            return
        if hasattr(mod, "encode") and not getattr(mod.encode, "__epona_eth_patched__", False):
            bound_enc = dc.encode
            if getattr(bound_enc, "__epona_eth_patched__", False):
                _patch(mod, "encode", bound_enc)
        if hasattr(mod, "decode") and not getattr(mod.decode, "__epona_eth_patched__", False):
            bound_dec = dc.decode
            if getattr(bound_dec, "__epona_eth_patched__", False):
                _patch(mod, "decode", bound_dec)
        root_mod = sys.modules.get("eth_abi")
        if root_mod is not None:
            _hook_eth_abi_root(root_mod)

    def _hook_eth_abi_root(mod: Any) -> None:
        abi_mod = sys.modules.get("eth_abi.abi")
        if abi_mod is None:
            return
        for attr_name in ("encode", "decode"):
            target = getattr(abi_mod, attr_name, None)
            if target is not None and hasattr(mod, attr_name):
                cur = getattr(mod, attr_name)
                if cur is not target and not getattr(cur, "__epona_eth_patched__", False):
                    _patch(mod, attr_name, target)

    # ------------------------------------------------------------------
    # 5. ape_ethereum.ecosystem (Ethereum.encode_calldata & decode_calldata)
    # ------------------------------------------------------------------
    # Keyed by id(abi) -> (weakref.ref(abi), plan) to avoid MethodABI.__hash__/__eq__ overhead.
    abi_plan_cache: dict[int, tuple[Any, tuple[tuple[str, ...], tuple[str, ...]] | None]] = {}

    def _compile_ape_method(abi: Any) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
        aid = id(abi)
        entry = abi_plan_cache.get(aid)
        if entry is not None and entry[0]() is abi:
            return entry[1]
        inputs = getattr(abi, "inputs", None)
        plan: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        if inputs is not None:
            types_list: list[str] = []
            names_list: list[str] = []
            ok = True
            for idx, inp in enumerate(inputs):
                ctype = getattr(inp, "canonical_type", None)
                if not isinstance(ctype, str) or "(" in ctype:
                    ok = False
                    break
                types_list.append(ctype)
                names_list.append(sys.intern(inp.name or str(idx)))
            if ok:
                plan = (tuple(types_list), tuple(names_list))
        if len(abi_plan_cache) >= 512:
            abi_plan_cache.clear()
        try:
            ref = weakref.ref(abi, lambda _r, _k=aid: abi_plan_cache.pop(_k, None))
            abi_plan_cache[aid] = (ref, plan)
        except TypeError:
            pass
        return plan

    def _hook_ape_ecosystem(mod: Any) -> None:
        eth_cls = getattr(mod, "Ethereum", None)
        if eth_cls is None:
            return
        try:
            from ape.types.units import CurrencyValueComparable
            from eth_pydantic_types.hex.bytes import HexBytes
        except ImportError:
            return

        bytes_new = bytes.__new__
        fast_hexbytes = functools.partial(bytes_new, HexBytes)

        orig_enc = getattr(eth_cls, "encode_calldata", None)
        if orig_enc is not None and not getattr(orig_enc, "__epona_eth_patched__", False):
            @functools.wraps(orig_enc)
            def _ape_encode_calldata_fast(self: Any, abi: Any, *args: Any) -> Any:
                if type(self) is eth_cls:
                    plan = _compile_ape_method(abi)
                    if plan is not None:
                        types_tup, _ = plan
                        if not types_tup and not args:
                            hits["ape.encode_calldata"] += 1
                            return bytes_new(HexBytes, b"")
                        if len(args) == len(types_tup):
                            raw = try_abi_enc(types_tup, args)
                            if raw is not sentinel:
                                hits["ape.encode_calldata"] += 1
                                return bytes_new(HexBytes, raw)
                fallbacks["ape.encode_calldata"] += 1
                return orig_enc(self, abi, *args)

            _patch(eth_cls, "encode_calldata", _ape_encode_calldata_fast)

        orig_dec = getattr(eth_cls, "decode_calldata", None)
        if orig_dec is not None and not getattr(orig_dec, "__epona_eth_patched__", False):
            @functools.wraps(orig_dec)
            def _ape_decode_calldata_fast(self: Any, abi: Any, calldata: Any) -> Any:
                if type(self) is eth_cls:
                    plan = _compile_ape_method(abi)
                    if plan is not None:
                        types_tup, names_tup = plan
                        res = try_abi_dec(
                            types_tup, calldata, False, True,
                            CurrencyValueComparable, fast_hexbytes, names_tup,
                        )
                        if res is not sentinel:
                            hits["ape.decode_calldata"] += 1
                            return res
                fallbacks["ape.decode_calldata"] += 1
                return orig_dec(self, abi, calldata)

            _patch(eth_cls, "decode_calldata", _ape_decode_calldata_fast)

    def _uninstall_eth_hooks() -> None:
        for owner, attr, orig in reversed(saved):
            try:
                setattr(owner, attr, orig)
            except (AttributeError, TypeError):
                pass
        saved.clear()
        ck_wrappers.clear()
        rlp_wrappers.clear()
        verified_regs.clear()
        abi_plan_cache.clear()

    registry.register_module_hook("eth_utils.address", _hook_eth_utils_address)
    registry.register_module_hook("eth_utils.crypto", _hook_eth_utils_crypto)
    registry.register_module_hook("eth_utils", _hook_eth_utils_root)
    registry.register_module_hook("rlp.codec", _hook_rlp_codec)
    registry.register_module_hook("rlp", _hook_rlp_root)
    registry.register_module_hook("eth_abi.registry", _hook_eth_abi_registry)
    registry.register_module_hook("eth_abi.codec", _hook_eth_abi_codec)
    registry.register_module_hook("eth_abi.abi", _hook_eth_abi_abi)
    registry.register_module_hook("eth_abi", _hook_eth_abi_root)
    registry.register_module_hook("ape_ethereum.ecosystem", _hook_ape_ecosystem)
    registry.register_uninstall_hook(_uninstall_eth_hooks)
