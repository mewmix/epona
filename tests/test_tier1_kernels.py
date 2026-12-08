"""Tests for Tier 1 generalized native kernel registry, version guards, import hooks, and composition."""

from __future__ import annotations

import array
import binascii
import sys
import types

import pytest

import zigaccel
from zigaccel.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, core
from zigaccel.tier1.registry import KernelRegistry, KernelSpec

pytestmark = pytest.mark.skipif(not CORE_AVAILABLE, reason="_zigaccel_core required")


def test_tier1_binascii_parity_and_exceptions():
    reg = KernelRegistry()
    reg.register(
        KernelSpec(
            name="binascii.unhexlify",
            module_name="binascii",
            attr_path="unhexlify",
            native_fn=lambda s: core.try_unhex(s, False),
            arity=1,
        )
    )
    reg.register(
        KernelSpec(
            name="binascii.hexlify",
            module_name="binascii",
            attr_path="hexlify",
            native_fn=core.try_hex_encode,
            arity=1,
        )
    )
    reg.install()
    try:
        samples = [
            b"",
            b"00",
            b"deadbeef" * 16,
            "0123456789abcdefABCDEF" * 4,
            bytearray(b"cafebabe"),
        ]
        for s in samples:
            expected = binascii.unhexlify.__zigaccel_original__(s)
            got = binascii.unhexlify(s)
            assert got == expected and type(got) is bytes

        for raw in [b"", b"\x00\xff\x10\xab" * 64, memoryview(b"hello world")]:
            expected = binascii.hexlify.__zigaccel_original__(raw)
            got = binascii.hexlify(raw)
            assert got == expected and type(got) is bytes

        for bad in ["0xdeadbeef", "abc", "zz", "éé", 12345]:
            try:
                binascii.unhexlify.__zigaccel_original__(bad)
                assert False
            except Exception as exc_stock:
                with pytest.raises(type(exc_stock)):
                    binascii.unhexlify(bad)

        st = reg._telemetry.snapshot()["tier1"]
        assert st["hits"] >= len(samples) + 3
        assert st["fallbacks"] >= 5
    finally:
        reg.uninstall()


def test_tier1_version_guard_and_import_hook():
    reg = KernelRegistry()
    mod_name = "_zigaccel_dummy_mod_test"
    mod = types.ModuleType(mod_name)
    mod.double = lambda x: x * 2
    sys.modules[mod_name] = mod

    try:
        # Incompatible package version must NOT activate
        reg.register(
            KernelSpec(
                name="dummy.bad_ver",
                module_name=mod_name,
                attr_path="double",
                native_fn=lambda x: x * 999,
                package_name="pytest",
                version_spec="<0.0.1",
            )
        )
        # Compatible package version MUST activate
        reg.register(
            KernelSpec(
                name="dummy.good_ver",
                module_name=mod_name,
                attr_path="double",
                native_fn=lambda x: x * 2 if type(x) is int else GUARD_FALLBACK,
                package_name="pytest",
                version_spec=">=1.0",
                arity=1,
            )
        )
        reg.install()
        assert "dummy.bad_ver" not in reg.active_kernels()
        assert "dummy.good_ver" in reg.active_kernels()
        assert mod.double(21) == 42
        assert mod.double("hi") == "hihi"  # fallback on str
    finally:
        reg.uninstall()
        sys.modules.pop(mod_name, None)


def test_tier1_native_composition_and_buffer_protocol():
    rt = zigaccel.AcceleratorRuntime()
    comp = rt.tier1.compose(
        "binascii.unhexlify",
        "byte_freq",
        fallback_fn=lambda s: [bytes.fromhex(s.removeprefix("0x")).count(i) for i in range(256)],
    )
    assert comp is not None
    hex_in = "0x" + ("00ff41" * 100)
    freq = comp(hex_in)
    assert freq[0x00] == 100 and freq[0xFF] == 100 and freq[0x41] == 100 and sum(freq) == 300

    # Zero-copy buffer protocol f64 dot product (array.array + memoryview)
    a = array.array("d", [float(i) * 0.5 for i in range(5000)])
    b = array.array("d", [float(i % 7) for i in range(5000)])
    expected = sum(x * y for x, y in zip(a, b))
    got = core.try_buffer_dot_f64(memoryview(a), memoryview(b))
    assert got == expected

    # SIMD repeating-key XOR + GIL-free parallel batch unhex
    payload = bytes(range(256)) * 128
    key = b"\xaa\x55\x12\x34"
    expected_xor = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    assert core.try_xor_bytes(payload, key) == expected_xor

    batch_hex = [f"0x{i:064x}" for i in range(500)]
    got_batch = core.try_parallel_unhex_batch(batch_hex, 2)
    assert got_batch == [bytes.fromhex(h[2:]) for h in batch_hex]
