"""Differential fuzzing qualification for flat and recursive EVM ABI encoding/decoding
against stock `eth_abi`, covering malformed offsets, truncation, strict/non-strict padding,
signed integers, nested tuples, and nested static/dynamic arrays.
"""

from __future__ import annotations

import gc
import random
import sys
import pytest

eth_abi = pytest.importorskip("eth_abi")

import epona
from epona.native_loader import GUARD_FALLBACK, core


def _rand_prim(rng: random.Random, ty: str):
    if ty == "address":
        return "0x" + "".join(rng.choice("0123456789abcdef") for _ in range(40))
    if ty == "bool":
        return rng.choice([True, False])
    if ty == "bytes":
        return bytes(rng.getrandbits(8) for _ in range(rng.choice([0, 1, 7, 31, 32, 33, 65])))
    if ty == "string":
        return rng.choice(["", "a", "hello-epona", "渋谷 café " * 3, "x" * 33])
    if ty.startswith("bytes"):
        k = int(ty[5:])
        return bytes(rng.getrandbits(8) for _ in range(k))
    if ty.startswith("uint"):
        bits = int(ty[4:])
        hi = (1 << bits) - 1
        return rng.choice([0, 1, 42, hi, rng.randint(0, min(hi, (1 << 64) - 1))])
    if ty.startswith("int"):
        bits = int(ty[3:])
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
        return rng.choice([0, 1, -1, lo, hi, rng.randint(max(lo, -(1 << 63)), min(hi, (1 << 63) - 1))])
    raise ValueError(ty)


SCHEMAS = [
    ["(uint256,uint256[])[]"],
    ["(address,(int128,bytes)[])[]"],
    ["((int8,string),bool[2])[]"],
    ["uint256[][]"],
    ["(bytes4,uint8,int16,int256)[2]"],
    ["((uint256,int256)[2],bytes[])"],
    ["(int8,int16,int64,int128,int256)", "(uint8,uint64,uint256,bool,address)"],
    ["(bytes1,bytes4,bytes32,string,bytes)[]"],
]


def _gen_val(rng: random.Random, schema: str):
    if schema == "(uint256,uint256[])[]":
        return [(_rand_prim(rng, "uint256"), [_rand_prim(rng, "uint256") for _ in range(rng.randint(0, 4))])
                for _ in range(rng.randint(0, 4))]
    if schema == "(address,(int128,bytes)[])[]":
        return [(_rand_prim(rng, "address"), [(_rand_prim(rng, "int128"), _rand_prim(rng, "bytes")) for _ in range(rng.randint(0, 3))])
                for _ in range(rng.randint(0, 3))]
    if schema == "((int8,string),bool[2])[]":
        return [((_rand_prim(rng, "int8"), _rand_prim(rng, "string")), [_rand_prim(rng, "bool"), _rand_prim(rng, "bool")])
                for _ in range(rng.randint(0, 3))]
    if schema == "uint256[][]":
        return [[_rand_prim(rng, "uint256") for _ in range(rng.randint(0, 4))] for _ in range(rng.randint(0, 4))]
    if schema == "(bytes4,uint8,int16,int256)[2]":
        return [(_rand_prim(rng, "bytes4"), _rand_prim(rng, "uint8"), _rand_prim(rng, "int16"), _rand_prim(rng, "int256"))
                for _ in range(2)]
    if schema == "((uint256,int256)[2],bytes[])":
        return ([(_rand_prim(rng, "uint256"), _rand_prim(rng, "int256")) for _ in range(2)],
                [_rand_prim(rng, "bytes") for _ in range(rng.randint(0, 3))])
    if schema == "(int8,int16,int64,int128,int256)":
        return tuple(_rand_prim(rng, t) for t in ("int8", "int16", "int64", "int128", "int256"))
    if schema == "(uint8,uint64,uint256,bool,address)":
        return tuple(_rand_prim(rng, t) for t in ("uint8", "uint64", "uint256", "bool", "address"))
    if schema == "(bytes1,bytes4,bytes32,string,bytes)[]":
        return [tuple(_rand_prim(rng, t) for t in ("bytes1", "bytes4", "bytes32", "string", "bytes"))
                for _ in range(rng.randint(0, 3))]
    raise ValueError(schema)


def _assert_decode_parity(types: list[str], payload: bytes, strict: bool) -> None:
    try:
        ref = eth_abi.decode(types, payload, strict=strict)
        ref_err = None
    except Exception as e:
        ref = None
        ref_err = type(e)

    got = core.try_abi_decode(types, payload, 1 if strict else 0, 0, None, None, None)
    if ref_err is not None:
        assert got is GUARD_FALLBACK, (
            f"Expected GUARD_FALLBACK when eth_abi raises {ref_err.__name__} "
            f"(types={types}, strict={strict}, len={len(payload)}), got {got!r}"
        )
    else:
        if got is not GUARD_FALLBACK:
            assert got == ref, f"Decode mismatch (types={types}, strict={strict}): {got!r} != {ref!r}"


def test_recursive_abi_differential_fuzz_valid_and_mutated():
    rng = random.Random(20261214)

    for schema in SCHEMAS:
        for _ in range(25):
            vals = [_gen_val(rng, s) for s in schema]
            ref_enc = eth_abi.encode(schema, vals)
            got_enc = core.try_abi_encode(schema, vals)
            assert got_enc is not GUARD_FALLBACK
            assert got_enc == ref_enc

            # 1. Valid decode in both strict=True and strict=False (must hit natively!)
            for strict in (True, False):
                ref_dec = eth_abi.decode(schema, ref_enc, strict=strict)
                got_dec = core.try_abi_decode(schema, ref_enc, 1 if strict else 0, 0, None, None, None)
                assert got_dec is not GUARD_FALLBACK
                assert got_dec == ref_dec

            # 2. Truncation mutations
            if len(ref_enc) > 0:
                for cut in (0, 1, 15, 31, len(ref_enc) // 2, len(ref_enc) - 1):
                    if cut < len(ref_enc):
                        for strict in (True, False):
                            _assert_decode_parity(schema, ref_enc[:cut], strict)

            # 3. Adversarial word / offset / padding byte mutations
            if len(ref_enc) >= 32:
                nwords = len(ref_enc) // 32
                for _m in range(4):
                    buf = bytearray(ref_enc)
                    widx = rng.randrange(nwords)
                    mutation = rng.randrange(6)
                    if mutation == 0:
                        # Corrupt offset word to 0 (points into head -> InvalidPointer)
                        buf[widx * 32 : (widx + 1) * 32] = (0).to_bytes(32, "big")
                    elif mutation == 1:
                        # Corrupt offset word to 1 (unaligned < head -> InvalidPointer)
                        buf[widx * 32 : (widx + 1) * 32] = (1).to_bytes(32, "big")
                    elif mutation == 2:
                        # Huge offset (2^255 or len+64)
                        bad_off = rng.choice([len(buf) + 64, 1 << 65, 1 << 255])
                        buf[widx * 32 : (widx + 1) * 32] = bad_off.to_bytes(32, "big")
                    elif mutation == 3:
                        # Flip padding byte in word (catches strict & non-strict NonEmptyPaddingBytes)
                        buf[widx * 32 + rng.choice([0, 1, 11, 30, 31])] ^= rng.choice([0x01, 0x02, 0x80, 0xFF])
                    elif mutation == 4:
                        # Flip invalid UTF-8 byte in tail
                        pos = rng.randrange(len(buf))
                        buf[pos] = 0xFF
                    else:
                        # Random byte flip
                        pos = rng.randrange(len(buf))
                        buf[pos] ^= rng.randint(1, 255)
                    mutated = bytes(buf)
                    for strict in (True, False):
                        _assert_decode_parity(schema, mutated, strict)


def test_recursive_abi_end_to_end_exception_and_refcount_parity():
    """Verify full Tier 1 hooked eth_abi.decode raises identical exceptions on malformed payloads and is refcount-neutral."""
    types = ["(uint256,uint256[])[]"]
    valid = eth_abi.encode(types, [[(1, [2, 3]), (4, [])]])
    bad_cases = [
        (0).to_bytes(32, "big") + valid[32:],            # InvalidPointer (< head)
        (1).to_bytes(32, "big") + valid[32:],            # InvalidPointer (unaligned < head)
        valid[:-3],                                      # InsufficientDataBytes
        (32).to_bytes(32, "big") + (1).to_bytes(32, "big") + (0).to_bytes(32, "big") + b"\x00" * 32,
    ]
    ref_excs = []
    for payload in bad_cases:
        with pytest.raises(Exception) as ei:
            eth_abi.decode(types, payload, strict=True)
        ref_excs.append(ei.type)

    with epona.install(enable_tier2=False, enable_tier3=False) as rt:
        # Valid payload hits natively
        assert eth_abi.decode(types, valid, strict=True) == (((1, (2, 3)), (4, ())),)
        assert rt.stats()["tier1"]["hits"] >= 1
        # Malformed payloads raise the exact same exception types
        for payload, exp_exc in zip(bad_cases, ref_excs):
            with pytest.raises(exp_exc):
                eth_abi.decode(types, payload, strict=True)

    # Refcount neutrality on repeated nested encode/decode & fallback
    gc.collect()
    rc_before = sys.getrefcount(types)
    for _ in range(500):
        _ = core.try_abi_decode(types, valid, 1, 0, None, None, None)
        _ = core.try_abi_decode(types, bad_cases[0], 1, 0, None, None, None)
    gc.collect()
    assert sys.getrefcount(types) == rc_before
