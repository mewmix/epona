"""Differential, edge-case, and refcount tests for Zig Keccak-256, EIP-55, RLP, and EVM ABI codecs."""

from __future__ import annotations

import gc
import sys

import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core

pytestmark = pytest.mark.skipif(not CORE_AVAILABLE, reason="_epona_core required")


def test_keccak256_vectors_and_guards():
    assert core.try_keccak256_bytes(b"").hex() == (
        "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    )
    assert core.try_keccak256_text("transfer(address,uint256)").hex()[:8] == "a9059cbb"
    assert core.try_keccak256_bytes(bytearray(b"transfer(address,uint256)")).hex()[:8] == "a9059cbb"
    assert core.try_keccak256_hexstr("0x").hex() == (
        "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    )
    assert core.try_keccak256_hexstr("0xdeadbeef") == core.try_keccak256_bytes(b"\xde\xad\xbe\xef")
    # Guards: odd-length hex, invalid hex, non-bytes/str must return GUARD_FALLBACK
    assert core.try_keccak256_hexstr("0x1") is GUARD_FALLBACK
    assert core.try_keccak256_hexstr("0xzzzz") is GUARD_FALLBACK
    assert core.try_keccak256_bytes("not-bytes") is GUARD_FALLBACK
    assert core.try_keccak256_text(b"not-str") is GUARD_FALLBACK


def test_eip55_checksum_vectors_and_guards():
    vectors = [
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
        "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
        "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB",
        "0xD1220A0cf47c7B9Be7A2E6BA89F429762e7b9aDb",
        "0x52908400098527886E0F7030069857D2E4169EE7",
    ]
    for expected in vectors:
        assert core.try_to_checksum_address(expected.lower()) == expected
        assert core.try_to_checksum_address(expected.upper().replace("0X", "0x")) == expected
        assert core.try_to_checksum_address(expected[2:].lower()) == expected
        assert core.try_to_checksum_address(bytes.fromhex(expected[2:])) == expected
        assert core.try_is_checksum_address(expected) is True
        assert core.try_is_checksum_address(expected.lower()) is False

    assert core.try_to_checksum_address("0x1234") is GUARD_FALLBACK
    assert core.try_to_checksum_address(b"\x00" * 19) is GUARD_FALLBACK
    assert core.try_to_checksum_address("0x" + "zz" * 20) is GUARD_FALLBACK
    assert core.try_is_checksum_address(12345) is GUARD_FALLBACK


def test_rlp_vectors_canonical_validation_and_roundtrip():
    vectors = [
        (b"", "80"),
        (b"\x00", "00"),
        (b"\x0f", "0f"),
        (b"\x7f", "7f"),
        (b"\x80", "8180"),
        (b"dog", "83646f67"),
        ([b"cat", b"dog"], "c88363617483646f67"),
        ([], "c0"),
        ([[], [[]], [[], [[]]]], "c7c0c1c0c3c0c1c0"),
        (b"a" * 55, "b7" + "61" * 55),
        (b"a" * 56, "b838" + "61" * 56),
        ([b"", [b"cat", b"dog"], bytes(range(256))], None),
    ]
    for item, expected_hex in vectors:
        enc = core.try_rlp_encode(item)
        assert type(enc) is bytes
        if expected_hex is not None:
            assert enc.hex() == expected_hex
        dec = core.try_rlp_decode(enc, True)
        assert dec == item

    # Bytearray & tuple input support
    assert core.try_rlp_encode((bytearray(b"cat"), b"dog")).hex() == "c88363617483646f67"
    assert core.try_rlp_decode(bytearray.fromhex("c88363617483646f67"), True) == [b"cat", b"dog"]

    # Non-canonical & malformed RLP MUST return GUARD_FALLBACK in strict mode
    for bad in [
        b"",                     # empty input
        b"\x81\x05",             # non-canonical single byte < 0x80
        b"\xb8\x00" + b"a" * 56, # leading zero in length-of-length
        b"\xb8\x37" + b"a" * 55, # long string prefix for len < 56
        b"\xc1\x01\x02",         # trailing byte
        b"\x83ab",               # truncated string
        b"\xc5\x83cat",          # truncated list
    ]:
        assert core.try_rlp_decode(bad, True) is GUARD_FALLBACK

    # Unsupported Python types fall back cleanly
    assert core.try_rlp_encode(12345) is GUARD_FALLBACK
    assert core.try_rlp_encode("text") is GUARD_FALLBACK


def test_abi_static_dynamic_256bit_and_guards():
    types = [
        "uint256", "int256", "uint8", "int8", "bool",
        "address", "bytes4", "bytes", "string", "uint256[]", "address[2]",
    ]
    addr_lower = "0x52908400098527886e0f7030069857d2e4169ee7"
    addr_cksum = "0x52908400098527886E0F7030069857D2E4169EE7"
    values = [
        (1 << 256) - 1,
        -(1 << 255),
        255,
        -128,
        True,
        addr_cksum,
        b"\xde\xad\xbe\xef",
        b"fixture" * 41,
        "渋谷 café",
        [0, 1, (1 << 200) + 11],
        [addr_lower, addr_cksum],
    ]
    enc = core.try_abi_encode(types, values)
    assert type(enc) is bytes and len(enc) % 32 == 0

    dec_eth_abi = core.try_abi_decode(types, enc, True, False, None, None, None)
    assert dec_eth_abi == (
        (1 << 256) - 1,
        -(1 << 255),
        255,
        -128,
        True,
        addr_lower,
        b"\xde\xad\xbe\xef",
        b"fixture" * 41,
        "渋谷 café",
        (0, 1, (1 << 200) + 11),
        (addr_lower, addr_lower),
    )

    # Dict mode + checksum address + custom wrappers (Ape contract)
    class FakeInt(int):
        pass

    class FakeBytes(bytes):
        pass

    names = tuple(f"f{i}" for i in range(len(types)))
    dec_ape = core.try_abi_decode(types, enc, False, True, FakeInt, FakeBytes, names)
    assert type(dec_ape) is dict and len(dec_ape) == len(types)
    assert type(dec_ape["f0"]) is FakeInt and dec_ape["f0"] == (1 << 256) - 1
    assert type(dec_ape["f1"]) is FakeInt and dec_ape["f1"] == -(1 << 255)
    assert dec_ape["f5"] == addr_cksum
    assert type(dec_ape["f7"]) is FakeBytes and dec_ape["f7"] == b"fixture" * 41
    assert dec_ape["f8"] == "渋谷 café"
    assert type(dec_ape["f9"]) is list and all(type(x) is FakeInt for x in dec_ape["f9"])
    assert dec_ape["f10"] == [addr_cksum, addr_cksum]

    # Boundary & type-safety guards MUST return GUARD_FALLBACK
    assert core.try_abi_encode(["uint256"], [1 << 256]) is GUARD_FALLBACK
    assert core.try_abi_encode(["uint256"], [-1]) is GUARD_FALLBACK
    assert core.try_abi_encode(["uint256"], [True]) is GUARD_FALLBACK
    assert core.try_abi_encode(["int256"], [1 << 255]) is GUARD_FALLBACK
    assert core.try_abi_encode(["int256"], [-(1 << 255) - 1]) is GUARD_FALLBACK
    assert core.try_abi_encode(["int8"], [128]) is GUARD_FALLBACK
    assert core.try_abi_encode(["int8"], [-129]) is GUARD_FALLBACK
    assert core.try_abi_encode(["bytes4"], [b"ab"]) is GUARD_FALLBACK
    assert core.try_abi_encode(["bytes"], ["0x1234"]) is GUARD_FALLBACK
    assert core.try_abi_encode(["bool"], [1]) is GUARD_FALLBACK
    assert core.try_abi_encode(["(uint256,uint256)"], [(1, 2)]) == (1).to_bytes(32, "big") + (2).to_bytes(32, "big")
    assert core.try_abi_encode(["fixed128x18"], [1]) is GUARD_FALLBACK

    # Invalid UTF-8 in strict/non-strict string decoding falls back cleanly
    bad_utf8 = (32).to_bytes(32, "big") + (2).to_bytes(32, "big") + b"\xff\xfe" + b"\x00" * 30
    assert core.try_abi_decode(["string"], bad_utf8, True, False, None, None, None) is GUARD_FALLBACK
    # Non-zero trailing padding fails strict mode
    bad_pad = (32).to_bytes(32, "big") + (1).to_bytes(32, "big") + b"a" + b"\x01" + b"\x00" * 30
    assert core.try_abi_decode(["bytes"], bad_pad, True, False, None, None, None) is GUARD_FALLBACK

    # Refcount neutrality check
    gc.collect()
    rc_before = sys.getrefcount(values)
    for _ in range(2000):
        b = core.try_abi_encode(types, values)
        d = core.try_abi_decode(types, b, True, False, None, None, None)
        assert d[0] == (1 << 256) - 1
    gc.collect()
    assert sys.getrefcount(values) == rc_before


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("types, values, expected", [
    (["string"], ["epona-utf8"], ("epona-utf8",)),
    (["(uint256,string)"], [(7, "epona-utf8")], ((7, "epona-utf8"),)),
])
def test_abi_unicode_decode_error_fallback(types, values, expected, strict):
    encoded = core.try_abi_encode(types, values)
    assert type(encoded) is bytes
    assert core.try_abi_decode(types, encoded, strict, False, None, None, None) == expected
    assert encoded.count(b"epona-utf8") == 1
    invalid = encoded.replace(b"epona-utf8", b"\xffpona-utf8")
    assert core.try_abi_decode(types, invalid, strict, False, None, None, None) is GUARD_FALLBACK
    # The fallback must clear the handled exception, not poison later calls.
    assert core.try_abi_decode(types, encoded, strict, False, None, None, None) == expected


def test_live_ethereum_ecosystem_parity_and_uninstall():
    """When eth_utils/rlp/eth_abi/web3/ape are installed, verify 100% parity, Tier 1 hits, and clean uninstall."""
    eth_utils = pytest.importorskip("eth_utils")
    rlp = pytest.importorskip("rlp")
    eth_abi = pytest.importorskip("eth_abi")

    addr = "0x52908400098527886e0f7030069857d2e4169ee7"
    ref_ck = eth_utils.to_checksum_address(addr)
    ref_k = eth_utils.keccak(b"hello world")
    payload = [b"", [b"cat", b"dog"], bytes(range(256))]
    ref_rlp = rlp.encode(payload)
    abi_types = ["uint256", "bytes", "string", "address", "int256", "uint256[]"]
    abi_vals = [2**200 + 11, b"fixture" * 41, "渋谷 café", ref_ck, -(1 << 200), [1, 2, 3]]
    ref_abi_enc = eth_abi.encode(abi_types, abi_vals)
    ref_abi_dec = eth_abi.decode(abi_types, ref_abi_enc)

    orig_to_ck = eth_utils.to_checksum_address
    orig_rlp_enc = rlp.encode

    with epona.install(enable_zig_jit=False, enable_tier1=True, enable_tier2=False, enable_tier3=False) as rt:
        assert eth_utils.to_checksum_address(addr) == ref_ck
        assert eth_utils.is_checksum_address(ref_ck) is True
        assert eth_utils.keccak(b"hello world") == ref_k
        assert eth_utils.keccak(text="transfer(address,uint256)") == eth_utils.keccak(b"transfer(address,uint256)")
        assert rlp.encode(payload) == ref_rlp
        assert rlp.decode(ref_rlp) == payload
        enc = eth_abi.encode(abi_types, abi_vals)
        assert enc == ref_abi_enc
        assert eth_abi.decode(abi_types, enc) == ref_abi_dec
        # Verify exceptions still match stock exactly on fallback
        with pytest.raises(ValueError):
            eth_utils.to_checksum_address("not-an-address")
        with pytest.raises(rlp.DecodingError):
            rlp.decode(b"\x81\x05")
        st = rt.stats()["tier1"]
        assert st["hits"] >= 8, st
        assert st["fallbacks"] >= 2, st

    # Uninstall must restore exact original callables
    assert eth_utils.to_checksum_address is orig_to_ck
    assert rlp.encode is orig_rlp_enc
